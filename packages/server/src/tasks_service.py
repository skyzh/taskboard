"""Serve the React board and the shared task workflow from the SQLite ledger."""

from argparse import Namespace
from base64 import b64decode
from binascii import Error as Base64Error
from contextlib import ExitStack, closing, nullcontext
from datetime import date, datetime, timedelta, timezone
from functools import partial
import gzip
from hashlib import sha256
from html import escape
from hmac import compare_digest
from io import BytesIO
import json
import os
from pathlib import Path
import re
import signal
import socket
import sqlite3
import stat
from tempfile import TemporaryDirectory
from threading import Lock, current_thread, main_thread
from time import perf_counter_ns
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from uuid import UUID

from flask import Flask, Response, abort, g, jsonify, redirect, render_template_string, request, send_file, send_from_directory
from werkzeug.exceptions import NotFound, RequestEntityTooLarge
from werkzeug.middleware.dispatcher import DispatcherMiddleware

import tasks_audit as audit
import tasks_agent_usage
import tasks_api_usage
import tasks_ask_policy as ask_policy
import tasks_capacity as capacity
from taskboard_server import request_trace
import tasks_ticket_fields as ticket_fields
import tasks_rollouts as rollouts
import tasks_codex_usage
import tasks_attachments
from taskboard_server import (
    attachment_routes, board_watcher_config, hourly_alerts, inbox_preview, notification_plan, project_icons, public_knowledge,
    report_stage_sample, runtime_stage_sample, shared_asks, team_briefing, unified_inbox,
)
import tasks_core as ledger
import tasks_decision_edits as decision_edits
import tasks_fyi
import tasks_resources as resources
import tasks_relationships as relationships
import tasks_done_verifier as done_verifier
import tasks_wait_verifier as wait_verifier
import tasks_browser_push as browser_push
import tasks_maintenance as maintenance
import tasks_cue_pauses as cue_pauses
import tasks_goal_cadence as goal_cadence
import tasks_goal_list_evidence as goal_list_evidence
import tasks_goal_conversion as goal_conversion
import tasks_goal_outcomes as goal_outcomes
import tasks_goal_review_receipts as goal_review_receipts
import tasks_goal_work_setup as goal_work_setup
import tasks_goals as goals
import tasks_goal_offers as goal_offers
import tasks_guidance
import tasks_extensions as extensions
import tasks_history as history
import tasks_integration_stats as integration_stats
import tasks_knowledge as knowledge_records
import tasks_knowledge_relationships as knowledge_relationships
import tasks_merges as merges
import tasks_app_wake_activity as app_wake_activity
import tasks_goal_wake_receipts
import tasks_wake_delivery_history
import tasks_delivery_latency
import tasks_wake_history
import tasks_notification_log as notification_log
import tasks_wake_members as wake_members
import tasks_agent_delivery as agent_delivery
import tasks_watcher_health as watcher_health
import tasks_runtime_observations as runtime_observations
import tasks_oidc as oidc_auth
import tasks_oidc_members as oidc_members
import tasks_profiles as profiles
import tasks_projects as projects
import tasks_provider_collection as provider_collection
import tasks_references as references
import tasks_ring1 as ring1
import tasks_peer_asks as peer_asks
import tasks_postboards as postboards
from tasks_release_info import cli_version_notice, release_info
import tasks_recurring
import tasks_review_clock_handoff as review_clock_handoff
import tasks_releases as releases
import tasks_stamp
import tasks_stats
import tasks_wake_subscriptions as wake_subscriptions
import watches
import workers
import tasks_activity_deletions as activity_deletions
from taskboard_server import owner_progress, reporting, ticket_creates
import tasks_historical_activity as historical_activity
import tasks_storage
import tasks_workflow_settings as workflow_settings
from taskboard_server import request_reviews
from raft_auth import RaftAuth
from tasks_evidence_preview import read_image
from tasks_github import linked_source
import tasks_github_webhooks as github_webhooks
from tasks_queries import (
    BoardQueries, NEEDS_YOU_START, PACIFIC, SEARCH_RESULT_TYPES, TEAM_ASK_PROJECT, TEAM_ASK_RECHECK_ON,
    pacific_day, task_creation, team_ask_scope,
)
from tasks_raft import OWNERSHIP_CONDITIONS, signed_write_feedback
from tasks_ui_routes import BoardPage, board_return_allowed


from taskboard_client.connection import exact_person_id
from taskboard_client.wake_text import INBOX_BATCH_GUIDANCE
from taskboard_server.login import BrowserLogin, external_issuer
from taskboard_server.migrations.ask_rechecks import RECHECK_TABLES
from taskboard_server.migrations import audit_storage, principal_order, relationship_pair, admin_grants, owner_grants, assignee_watches, attachment_storage as attachment_schema, browser_push as push_schema, checklist, notification_preferences, publishing_instructions, review_receipts, rollout_storage
from taskboard_server.migrations.decision_reminders import DECISION_REMINDER_SCHEMA
from taskboard_server.migrations.merge_queue import CREATE_QUEUE
from taskboard_server.migrations.source_storage import INTAKE_ERRORS
from taskboard_server.migrations.settings import CREATE_SETTINGS
from taskboard_server import known_history as kh
from taskboard_server.migrate import SQLiteStartupTiming, postgres_engine, prepare_and_upgrade, sqlite_engine, startup_phase
from taskboard_server import done_evidence, startup_schema
from taskboard_server.migrations.attention import ATTENTION_SCHEMA
from taskboard_server.migrations.wait_links import ATTENTION_WAIT_SCHEMA
from taskboard_server.paths import CHECKOUT, DIST, PACKAGE
from taskboard_server.request_fields import (
    ACTION_ERROR_CODES,
    INBOX_REMINDER_VALUE,
    AdvisoryReasonRequired,
    RequestError,
    action_feedback,
    advisory_reason_fields,
    activity_details,
    activity_text as parse_activity_text,
    array_arg,
    day_arg,
    force_delivery,
    force_text,
    integer,
    inbox_reminder,
    local_defer_time,
    one_link,
    ordered_feed_cursor,
    page_args,
    queue_page_args,
    record_id,
    reminder_date,
    shared_ticket_search,
    status_arg,
    text,
    validate_advisory_reasons,
    time_zone_arg,
    writing_text as parse_writing_text,
)
from taskboard_server import (
    external_agents, github_wait_watcher, local_dri, personal_agents, personal_codex, project_admin, project_links, raft_channels,
    ongoing_trace, reports_presence, watcher_config, watcher_identity,
)
from taskboard_server import (
    project_dri_removal, project_lifecycle, site_branding, slow_requests, source_icons, wake_plan_receipts, wake_reports,
)
FRONTEND_BUILD_META = re.compile(rb'<meta name="tasks-frontend-build" content="([0-9a-f]{64})">')
FRONTEND_BUILD_HELP = "Run pnpm install --frozen-lockfile and pnpm run build in web/ to build the React board."
# Some Linux systems expose the host's localtime file alongside IANA zones.
LOCAL_ADDRESS = "127.0.0.1"
PORTAL_TOKEN_HEADER = "HTTP_X_PORTAL_UPSTREAM_TOKEN"
SAVED_PROFILE_READS = {
    "task", "team_briefing_read", "report_overview", "report_request_log", "raft_action_task", "raft_action_reports-summary",
    "notification_shared_asks", "raft_action_shared-asks", "notification_team_asks", "raft_action_team-asks",
    "project_icon",
}
ADVANCES = frozenset({
    *ledger.PROJECT_WRITER_TRANSITIONS,
    "assign-human", "redirect-decision", "withdraw-decision",
})
TRANSITION_OVERRIDE_FIELDS = {"force", "force_reason"}
WORKER_TRANSITIONS = frozenset({"start", "report", "collect", "stop"})


RESOURCE_ACTIONS = {
    "project-resources": "list", "resource-history": "history", "define-resource": "define",
    "claim-resource": "claim", "renew-resource": "renew", "release-resource": "release",
    "enqueue-resource": "enqueue", "cancel-resource-queue": "cancel",
}
RESOURCE_FIELDS = {
    "define": {"title", "conditions", "max_minutes", "capacity", "per_dri_cap", "release_policy"},
    "claim": {"request_key", "minutes", "checked_conditions", "ticket", "pr_url", "units"},
    "renew": {"request_key", "claim_id", "revision", "minutes"},
    "release": {"request_key", "claim_id", "revision"},
    "enqueue": {"request_key", "ticket", "minutes", "checked_conditions", "units"},
    "cancel": {"queue_id"},
}


NOTIFICATION_PREFERENCES = notification_preferences.CREATE


class WaitCycleConflict(RequestError):
    def __init__(self, labels, escalation):
        super().__init__("That would create a dependency cycle: " + " → ".join(labels) + ".", 409)
        self.path = labels
        self.escalation = escalation


class ProjectManagerOnly(RequestError):
    def __init__(self, message, action):
        super().__init__(message, 403)
        self.signed_endpoint = f"raft_action_{action}"


class AskAlreadyPending(RequestError):
    code = "ASK_ALREADY_PENDING"

    def __init__(self):
        super().__init__("This person already has an unanswered Ask on this ticket. Wait for their answer or confirm "
                         "another Ask with a reason.", 409)


class PeerContentConfirmationRequired(RequestError):
    code = "PEER_CONTENT_CONFIRMATION_REQUIRED"

    def __init__(self, message):
        super().__init__(message, 409)


class DecisionAskReplay(Exception):
    def __init__(self, response):
        self.response = response


class WaitCycleEscalated(Exception):
    """Return the already committed receipt for a replayed escalation."""


def connect(path):
    return tasks_storage.open_sqlite(path)


def check_tenant_directory(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700 or info.st_uid != os.geteuid():
        raise ValueError("Marketplace ledger directories must be private and owned by the service user.")


def marketplace_marker(db):
    if watches.has_table(db, "board_settings"):
        row = db.execute("SELECT value FROM board_settings WHERE key = 'marketplace_server_id'").fetchone()
        return row["value"] if row is not None else None
    return None


def prepare(database, url, server_id, *, marketplace=False, member_schema=None, history=None, oidc_issuer=None, initial_project=None,
            require_initial=False, legacy_preview=False, timing=None, finish=None, verify=None, explicit_upgrade=False, app_from=None, automatic=False,
            attachments=False, push_enabled=False):
    if marketplace and database.exists():
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as existing:
            existing.row_factory = sqlite3.Row
            if marketplace_marker(existing) != server_id:
                raise ValueError("The selected ledger is not a Marketplace ledger for this Server.")
    strict = member_schema is not None or history is not None
    if strict:
        if history is not None:
            history.require_file(database)
        else:
            kh.need(database.is_file())
    else:
        database.parent.mkdir(parents=True, exist_ok=True)

    def finish_sqlite(db):
        # SQLite receipt inventory explicitly uses the index installed by revision 0011.
        goal_review_receipts.upgrade(db)
        if not legacy_preview:
            ledger.upgrade_completion_parks(db)
        if finish is not None:
            return finish(db)

    return prepare_and_upgrade(sqlite_engine(database, initialize=not strict), partial(
        prepare_ledger, url=url, server_id=server_id, marketplace=marketplace, oidc_issuer=oidc_issuer,
        initial_project=initial_project, require_initial=require_initial, legacy_preview=legacy_preview, timing=timing,
    ), member_schema=member_schema, history=history, timing=timing, finish=finish_sqlite, verify=verify, explicit_upgrade=explicit_upgrade, app_from=app_from, automatic=automatic, attachments=attachments, push_enabled=push_enabled)


def prepare_ledger(db, url, server_id, *, marketplace=False, oidc_issuer=None, initial_project=None,
                   require_initial=False, legacy_preview=False, timing=None):
    with startup_phase(timing, "ledger_schema"):
        ledger.ensure_schema(db, seed_legacy_project=legacy_preview and initial_project is None, versioned=True)
    relationships.ensure_schema(db, versioned=True)
    relationship_pair.install(db)
    projects.bootstrap(db, initial_project, required=require_initial)
    if marketplace:
        db.execute("INSERT INTO board_settings VALUES ('marketplace_server_id', ?) ON CONFLICT (key) DO NOTHING", (server_id,))
    profiles.ensure_principals(db, versioned=True)
    resources.ensure_schema(db)
    agent_delivery.ensure_schema(db)
    local_dri.ensure_schema(db)
    if oidc_issuer is not None:
        if marketplace_marker(db) is not None:
            raise ValueError("OpenID Connect cannot use a Marketplace ledger.")
        oidc_members.bind_issuer(db, oidc_issuer)
    db.execute(goals.SCHEMA)
    goals.ensure_extended_schema(db)
    with startup_phase(timing, "goal_migration"):
        goals.migrate_goal_tickets(db)
    goal_outcomes.ensure_schema(db, versioned=True)
    runtime_observations.ensure_schema(db)
    db.execute(profiles.IMPORT_SCHEMA)
    extensions.ensure_schema(db)
    for statement in (*provider_collection.SCHEMA, *github_webhooks.SCHEMA, *public_knowledge.SCHEMA):
        db.execute(statement)
    knowledge_records.ensure_schema(db)
    with startup_phase(timing, "knowledge_migration"):
        # Fresh ledgers have no legacy decisions. The migration installs tags before 0016.
        if watches.has_table(db, "task_tags"):
            knowledge_records.migrate_records(db)
    db.execute(unified_inbox.WATCHED_DEFERRALS)
    if not (marketplace or legacy_preview):
        decision_edits.ensure_schema(db)
    db.execute(NOTIFICATION_PREFERENCES)
    notification_log.ensure_schema(db)
    wake_members.ensure_schema(db)
    wake_plan_receipts.ensure_schema(db)
    _bind_board_settings(db, url, server_id, allow_url_change=True)
    with startup_phase(timing, "peer_title_refresh"):
        peer_asks.refresh_generated_titles(db)


def _bind_board_settings(db, url, server_id, *, allow_url_change):
    pinned = db.execute("SELECT value FROM board_settings WHERE key = 'raft_server_id'").fetchone()
    if pinned and server_id and pinned["value"] != server_id:
        raise ValueError("The task ledger is already bound to another Raft Server.")
    current = ledger.live_board_url(db) if url else None
    if url and current != url:
        if current and not allow_url_change:
            raise ValueError("The PostgreSQL board is configured for a different URL.")
        db.execute("INSERT INTO board_settings VALUES ('live_url', ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value", (url,))
        audit.record(db, scope="operator", actor=None, operation="set",
                     record_type="board_setting", record_id="live_url", at=ledger.timestamp())
    if server_id and pinned is None:
        db.execute("INSERT INTO board_settings VALUES ('raft_server_id', ?)", (server_id,))
        audit.record(db, scope="operator", actor=None, operation="set",
                     record_type="board_setting", record_id="raft_server_id", at=ledger.timestamp())


def prepare_postgres(dsn, url, server_id, *, member_schema=None, history=None, oidc_issuer=None, initial_project=None,
                     require_initial=False, finish=None, verify=None, snapshot_import=False, fixed_server_import=False, explicit_upgrade=False, app_from=None, automatic=False,
                     attachments=False, push_enabled=False, marketplace=False):
    def finish_postgres(connection):
        db = tasks_storage.Postgres(connection=connection)
        goal_review_receipts.upgrade(db)
        ledger.upgrade_completion_parks(db)
        if finish is not None:
            return finish(connection)

    return prepare_and_upgrade(postgres_engine(dsn), partial(
        prepare_postgres_ledger, marketplace=marketplace, url=url, server_id=server_id, oidc_issuer=oidc_issuer,
        initial_project=initial_project, require_initial=require_initial,
    ), finish=finish_postgres, member_schema=member_schema, history=history, verify=verify, snapshot_import=snapshot_import, fixed_server_import=fixed_server_import,
       explicit_upgrade=explicit_upgrade, app_from=app_from, automatic=automatic,
       attachments=attachments, push_enabled=push_enabled)


def prepare_postgres_ledger(connection, url, server_id, *, oidc_issuer, initial_project, require_initial, marketplace=False):
    db = tasks_storage.Postgres(connection=connection)
    version = db.execute("SELECT schema_version FROM taskboard_writer WHERE id = 1").fetchone()[0]
    if version and marketplace_marker(db) != (server_id if marketplace else None):
        raise ValueError("Marketplace ledger binding mismatch.")
    if version == 0:
        prepare_ledger(db, url, server_id, marketplace=marketplace, oidc_issuer=oidc_issuer,
                       initial_project=initial_project, require_initial=require_initial)
        audit_storage.install(db)
        principal_order.install(db)
        db.execute("UPDATE taskboard_writer SET schema_version = 1 WHERE id = 1")
    else:
        ledger.ensure_record_kind(db)
        historical_activity.ensure_schema(db, versioned=True)
        db.execute(activity_deletions.SCHEMA)
        profiles.ensure_principals(db, versioned=True)
        resources.ensure_schema(db)
        agent_delivery.ensure_schema(db)
        db.execute(unified_inbox.WATCHED_DEFERRALS)
        decision_edits.ensure_schema(db)
        relationships.ensure_schema(db, versioned=True)
        relationship_pair.install(db)
        projects.bootstrap(db, initial_project, required=require_initial)
        tasks_recurring.ensure_project_binding(db)
        projects.ensure_alias_schema(db)
        ring1.ensure_schema(db)
        local_dri.ensure_schema(db)
        _bind_board_settings(db, url, server_id, allow_url_change=False)
        if oidc_issuer is not None:
            oidc_members.bind_issuer(db, oidc_issuer)
        goals.ensure_extended_schema(db)
        goals.migrate_goal_tickets(db)
        goal_outcomes.ensure_schema(db, versioned=True)
        runtime_observations.ensure_schema(db)
        db.execute(NOTIFICATION_PREFERENCES)
        notification_log.ensure_schema(db)
        wake_members.ensure_schema(db)
        wake_plan_receipts.ensure_schema(db)
        extensions.ensure_schema(db)
        for statement in (*peer_asks.SCHEMA, *provider_collection.SCHEMA, *github_webhooks.SCHEMA, *public_knowledge.SCHEMA):
            db.execute(statement)
        knowledge_records.ensure_schema(db)
        knowledge_records.migrate_records(db)
        peer_asks.refresh_generated_titles(db)



def set_oidc_member(database, issuer, subject, *, admitted, ledger_key=None, name=None):
    return _set_browser_member(database, issuer=oidc_members.issuer_url(issuer), subject=subject,
                               admitted=admitted, ledger_key=ledger_key, name=name)


def set_login_member(database, issuer, subject, *, admitted, ledger_key=None, name=None, postgres_dsn=None):
    """Provision the exact subject of a deployment-configured browser provider."""
    issuer_key = external_issuer(issuer)
    if postgres_dsn:
        if database is not None:
            raise ValueError("Choose a SQLite ledger or a PostgreSQL connection.")
        with closing(tasks_storage.Postgres(postgres_dsn)) as db:
            return _set_browser_member_on(db, issuer_key, subject, admitted=admitted, ledger_key=ledger_key, name=name)
    return _set_browser_member(Path(database), issuer=issuer_key, subject=subject, admitted=admitted,
                               ledger_key=ledger_key, name=name)


def _set_browser_member(database, *, issuer, subject, admitted, ledger_key, name):
    if not admitted and not database.is_file():
        raise ValueError("This subject has no membership.")
    if not oidc_members.valid_subject(subject):
        raise ValueError("Provide the exact verified subject.")
    prepare(database, None, None)
    with closing(connect(database)) as db:
        return _set_browser_member_on(db, issuer, subject, admitted=admitted, ledger_key=ledger_key, name=name)


def set_oidc_member_on(db, issuer, subject, *, admitted, ledger_key=None, name=None):
    return _set_browser_member_on(db, oidc_members.issuer_url(issuer), subject,
                                  admitted=admitted, ledger_key=ledger_key, name=name)


def _set_browser_member_on(db, issuer, subject, *, admitted, ledger_key, name):
    if not oidc_members.valid_subject(subject):
        raise ValueError("Provide the exact verified subject.")
    with tasks_storage.write(db):
        if marketplace_marker(db) is not None:
            raise ValueError("Member-based sign-in cannot use a Marketplace ledger.")
        oidc_members.bind_issuer(db, issuer)
        key, changed = oidc_members.set_membership(
            db, issuer, subject, admitted=admitted, ledger_key=ledger_key, name=name,
        )
        if changed:
            audit.record(db, scope="operator", actor=None, operation="admit" if admitted else "revoke",
                         record_type="oidc_membership", record_id=key, at=ledger.timestamp())
            ledger.bump_revision(db)
    return key


def bind_owner(database, server_id, kind, subject, ledger_key):
    if not database.is_file():
        raise ValueError("Select an initialized ledger and an existing local name.")
    with closing(connect(database)) as db:
        bind_owner_on(db, server_id, kind, subject, ledger_key)


def bind_owner_on(db, server_id, kind, subject, ledger_key):
    server_id = str(UUID(server_id))
    subject = str(UUID(subject))
    if ledger_key.startswith("raft:"):
        raise ValueError("Select an initialized ledger and an existing local name.")
    with tasks_storage.write(db):
        if not db.execute(
            """
            SELECT 1 FROM tasks WHERE dri = ? UNION ALL
            SELECT 1 FROM events WHERE actor = ? OR waiting_on = ? LIMIT 1
            """, (ledger_key, ledger_key, ledger_key),
        ).fetchone():
            raise ValueError("This name does not appear in the selected ledger.")
        tasks_storage.require_operator_settings(db)
        profiles.ensure_principals(db)
        added = db.execute("INSERT INTO board_settings (key, value) VALUES ('raft_server_id', ?) ON CONFLICT (key) DO NOTHING", (server_id,))
        if db.execute("SELECT value FROM board_settings WHERE key = 'raft_server_id'").fetchone()[0] != server_id:
            raise ValueError("The task ledger is already bound to another Raft Server.")
        if added.rowcount:
            audit.record(db, scope="operator", actor=None, operation="set",
                         record_type="board_setting", record_id="raft_server_id", at=ledger.timestamp())
        before = db.total_changes
        profiles.bind_legacy(db, server_id, kind, subject, ledger_key)
        if db.total_changes != before:
            audit.record(db, scope="operator", actor=None, operation="bind-owner",
                         record_type="owner_binding", record_id=ledger_key, at=ledger.timestamp())


def import_assignee(database, owner, record, image):
    with closing(connect(database)) as db:
        import_assignee_on(db, owner, record, image)


def import_assignee_on(db, owner, record, image):
    with tasks_storage.write(db):
        tasks_storage.require_operator_settings(db)
        profiles.ensure_principals(db)
        db.execute(profiles.IMPORT_SCHEMA)
        if profiles.import_assignee(db, owner, record, image):
            audit.record(db, scope="operator", actor=None, operation="import-assignee",
                         record_type="assignee_profile", record_id=owner, at=ledger.timestamp())
            ledger.bump_revision(db)


def preview_snapshot(source, directory):
    """Pin one committed read view, including WAL frames, before copying pages."""
    if not source.is_file():
        raise ValueError("Select an existing SQLite ledger for local preview.")
    snapshot = Path(directory) / "preview.sqlite3"

    def check_step(status, remaining, total):
        # Connection.backup otherwise retries a busy database indefinitely.
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise ValueError("The ledger is busy. Retry local preview later.")

    with closing(tasks_storage.open_sqlite(source, write_existing=False)) as reader:
        reader.execute("BEGIN")
        if not all(tasks_storage.has_table(reader, table) for table in ("tasks", "events")):
            raise ValueError("Select an initialized SQLite ledger for local preview.")
        with closing(sqlite3.connect(snapshot)) as copy:
            reader.backup(copy, pages=128, progress=check_step)
            if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or copy.execute(
                "PRAGMA foreign_key_check"
            ).fetchone():
                raise ValueError("The local preview snapshot failed SQLite validation.")
    return snapshot


def create_app(
    database, *,
    public_url,
    raft_config=None,
    local_readonly=False,
    portal_reader=False,
    portal_upstream_token=None,
    identity_provider=None,
    github_reader=None,
    dist=DIST,
    creation_default_subject=None,
    websocket_revisions=False,
    marketplace_root=None,
    project_roster=None,
    project_admin_subject=None,
    release_queue_ticket=None,
    watcher_measurement_ticket=None,
    oidc_config=None,
    login_provider=None,
    postgres_dsn=None,
    postgres_runtime=None,
    sqlite_runtime=None,
    github_merge_projects=(),
    peer_review_advisory_projects=(),
    raft_channel_lookup=None,
    public_raft_channel_urls=None,
    project_extensions=None,
    evidence_readers=None,
    stats_github_coverage_projects=(),
    github_webhook_secrets=None,
    stamp_reader=None,
    codex_usage=None,
    agent_usage_snapshot=None,
    api_usage=False,
    codex_snapshot_uploader=None,
    codex_snapshot_upload_sources=None,
    personal_codex_pilot=None,
    personal_agent_tailnet_subject=None,
    local_dri_delivery_reads=False,
    agent_guidance=None,
    progress_prompt_minutes=None,
    initial_project=None,
    browser_push_config=None,
    demo_review_config=None,
    attachment_storage=None,
    runtime_pilot=None,
    runtime_enrollments=None,
    runtime_stage_probe=None,
    dev_ongoing_trace=None,
    external_agent_pilot=False,
    external_agent_manager=None,
    team_dri_project=None,
    github_wait_watcher_project=None,
    decision_answer_edits=False,
    branding=None,
    source_icon_rules=None,
    schema_startup=None,
    schema_operation=None, app_from=None,
    validate_retained=False, retained_policy=None,
):
    """Configure the board with Raft, OIDC, or one deployment-provided login adapter."""
    from taskboard_server import notification_history
    notification_guard = notification_history.configured(
        marketplace_root is not None or local_readonly or validate_retained
        or schema_operation not in (None, 'check', 'check-upgrade', 'upgrade')
    )
    if login_provider is not None and oidc_config is not None:
        raise ValueError("Configure one browser login provider.")
    if demo_review_config is not None:
        from taskboard_server import demo_review

        demo_config = Namespace(**demo_review.json_object(demo_review_config))
        if not demo_review.REPO.fullmatch(demo_config.repository) or not demo_review.COMMIT.fullmatch(demo_config.baseline):
            raise ValueError("Configure the exact demo repository and approved baseline.")
        demo_config.roster = project_roster or {}
    member_mode = "external" if login_provider is not None else "oidc" if oidc_config is not None else None
    if initial_project is None or source_icon_rules is None or schema_startup is None:
        settings = projects.load_server_settings(os.environ.get("TASKS_SERVER_CONFIG") or None)
        if initial_project is None:
            initial_project = projects.configured_initial_project(settings)
        if source_icon_rules is None:
            source_icon_rules = source_icons.parse_rules((settings or {}).get("source_icon_rules"))
        if schema_startup is None:
            schema_startup = startup_schema.startup_policy(settings)
    if schema_startup not in ("auto", "validate-only"):
        raise ValueError("Set [schema] startup to 'auto' or 'validate-only'.")
    agent_guidance = agent_guidance or tasks_guidance.AgentGuidance()
    try:
        progress_prompt_interval = timedelta(minutes=int(str(progress_prompt_minutes or 0)))
        if progress_prompt_interval < timedelta(0):
            raise ValueError
    except (OverflowError, ValueError):
        raise ValueError("Set TASKS_PROGRESS_PROMPT_MINUTES to a non-negative whole number of minutes.") from None
    peer_review_advisory_projects = frozenset(projects.prefix(p) for p in peer_review_advisory_projects)
    github_merge_projects = frozenset(projects.prefix(project) for project in github_merge_projects)
    stats_github_coverage_projects = frozenset(projects.prefix(project) for project in stats_github_coverage_projects)
    if creation_default_subject:
        try:
            creation_default_subject = str(UUID(creation_default_subject))
        except ValueError as error:
            raise ValueError("Set TASKS_NEW_TASKS_DEFAULT_SUBJECT to a verified human subject UUID.") from error
    marketplace = marketplace_root is not None
    if (marketplace or local_readonly) and (schema_startup == "validate-only" or schema_operation is not None):
        raise ValueError("Configured schema validation requires a single shared ledger.")
    if attachment_storage is not None and (marketplace or local_readonly):
        raise ValueError("Ticket attachment storage requires a single shared board.")
    if (isinstance(attachment_storage, tasks_attachments.FilesystemStorage)
            and attachment_storage.root.is_relative_to(Path(dist).resolve())):
        raise ValueError("Place the private attachment directory outside the served web assets.")
    personal_api_enabled = bool(
        not marketplace and not local_readonly and member_mode is None and (raft_config or {}).get("server_id")
    )
    if validate_retained and (not personal_api_enabled or not portal_reader or postgres_dsn
                           or schema_operation is not None or schema_startup != "validate-only" or not database.is_file()):
        raise ValueError("Retained startup requires an existing fixed-server SQLite portal using validation.")
    runtime_enrollments = dict(runtime_enrollments or {})
    if runtime_pilot is not None:
        project, subject = runtime_pilot
        runtime_enrollments[project] = runtime_enrollments.get(project, frozenset()) | {subject}
    if runtime_enrollments and not personal_api_enabled:
        raise ValueError("Runtime reporting requires a fixed-server Raft board with the operator deferral timer.")
    if runtime_stage_probe is not None and not personal_api_enabled:
        raise ValueError("Runtime stage sampling requires a fixed-server Raft board.")
    report_probe = None
    if isinstance(runtime_stage_probe, report_stage_sample.ReportAggregate):
        report_probe, runtime_stage_probe = runtime_stage_probe, None
    if project_admin_subject is not None:
        if not personal_api_enabled:
            raise ValueError("Project administration requires a fixed-server Raft board.")
        try:
            project_admin_subject = str(UUID(project_admin_subject))
        except ValueError as error:
            raise ValueError("Set TASKS_PROJECT_ADMIN_HUMAN_SUBJECT to a verified human subject UUID.") from error
    if (external_agent_pilot or github_wait_watcher_project is not None) and (
        marketplace or local_readonly or not (
            (personal_api_enabled and project_admin_subject is not None)
            or (member_mode is not None and external_agent_manager)
        )
    ):
        raise ValueError("Configure one shared board and an authenticated manager for external agent enrollment.")
    if team_dri_project is not None:
        if not personal_api_enabled:
            raise ValueError("Team DRI enrollment requires a fixed-server shared board with Raft sign-in.")
        team_dri_project = projects.prefix(team_dri_project)
    if github_wait_watcher_project is not None:
        github_wait_watcher_project = projects.prefix(github_wait_watcher_project)
    external_agent_auth = external_agent_pilot or team_dri_project is not None or github_wait_watcher_project is not None
    if personal_agent_tailnet_subject is not None:
        if not personal_api_enabled:
            raise ValueError("Personal Agents tailnet access requires a fixed-server shared board with Raft sign-in.")
        try:
            personal_agent_tailnet_subject = str(UUID(personal_agent_tailnet_subject))
        except ValueError as error:
            raise ValueError("Set TASKS_PERSONAL_AGENTS_TAILNET_SUBJECT to a verified human subject UUID.") from error
    if personal_codex_pilot and (marketplace or local_readonly or not (raft_config or {}).get("server_id")):
        raise ValueError("Personal Codex reporting requires a fixed-server shared board with Raft sign-in.")
    public_raft_links = {} if marketplace or local_readonly else project_links.public_raft_links(public_raft_channel_urls)
    if api_usage and (marketplace or local_readonly or not (raft_config or {}).get("server_id")):
        raise ValueError("Use request usage diagnostics on a fixed Raft board.")
    if agent_usage_snapshot and (marketplace or local_readonly or not (raft_config or {}).get("server_id")):
        raise ValueError("Use an agent usage snapshot on a fixed Raft board.")
    if codex_usage and (marketplace or local_readonly or not (raft_config or {}).get("server_id")):
        raise ValueError("Codex usage requires a private shared board with server-bound Raft sign-in.")
    if codex_snapshot_uploader is not None:
        if not codex_usage or len(codex_usage.sources) != 2 or identity_provider is not None:
            raise ValueError("Codex snapshot upload requires two configured sources and Raft sign-in.")
        try:
            codex_snapshot_uploader = str(UUID(codex_snapshot_uploader))
        except ValueError as error:
            raise ValueError("Set TASKS_CODEX_SNAPSHOT_UPLOADER_SUBJECT to a verified Raft agent subject UUID.") from error
        if not codex_snapshot_upload_sources:
            raise ValueError("Set TASKS_CODEX_SNAPSHOT_UPLOAD_SOURCES to two disposable snapshot destinations.")
        upload_sources = tasks_codex_usage.labeled_sources(codex_snapshot_upload_sources)
        viewer_paths = {path.resolve() for _, path in codex_usage.sources}
        if viewer_paths.intersection(path.resolve() for _, path in upload_sources):
            raise ValueError("Keep the upload destinations separate from the viewer's snapshot files.")
    project_extensions = project_extensions or {}
    if github_wait_watcher_project is not None:
        rule = project_extensions.get(github_wait_watcher_project, {}).get(extensions.EVENTS)
        if rule is None or rule.merge is None:
            raise ValueError("Configure a GitHub Events merge rule for the standalone watcher project.")
    webhook_secrets = github_webhooks.configuration(github_webhook_secrets, project_extensions)
    stamp_repositories = {project: settings[extensions.STAMP_REVIEWS]
                          for project, settings in project_extensions.items() if extensions.STAMP_REVIEWS in settings}
    stamp_reader = stamp_reader if stamp_reader is not None else tasks_stamp.StampReader()
    if project_extensions and (marketplace or local_readonly):
        raise ValueError("Enable project extensions on a shared board.")
    if postgres_dsn and database is not None:
        raise ValueError("Choose a SQLite ledger or a PostgreSQL connection.")
    if postgres_runtime is not None and (marketplace or local_readonly):
        raise ValueError("A shared connection pool cannot serve isolated ledgers.")
    if member_mode is not None and (
        raft_config is not None or identity_provider is not None or marketplace
        or portal_reader or local_readonly or creation_default_subject is not None or project_roster is not None
    ):
        label = "OpenID Connect" if member_mode == "oidc" else "The configured login provider"
        raise ValueError(f"Use {label} without Raft, Marketplace, portal-reader, or local preview settings.")
    if watcher_measurement_ticket is not None:
        project, number = projects.identifier(watcher_measurement_ticket)
        watcher_measurement_ticket = f"{project}-{number}"
    if release_queue_ticket is not None:
        try:
            project, number = projects.identifier(release_queue_ticket.strip())
            if not projects.release_queue_enabled(project):
                raise ValueError
            release_queue_ticket = f"{project}-{number}"
        except ValueError as error:
            raise ValueError("Set TASKS_RELEASE_QUEUE_TICKET to a Taskboard ticket such as T-78.") from error
    if marketplace:
        if (database is not None or not raft_config or raft_config.get("server_id") is not None
                or local_readonly or portal_reader or portal_upstream_token is not None
                or identity_provider is not None or github_reader is not None
                or creation_default_subject is not None or websocket_revisions or project_roster is not None
                or watcher_measurement_ticket is not None):
            raise ValueError("Marketplace mode uses its own tenant root and server-bound Raft sign-in.")
        tenants = Path(marketplace_root)
        if not tenants.is_absolute():
            raise ValueError("Use an absolute directory for Marketplace ledgers.")
        tenants.mkdir(mode=0o700, parents=True, exist_ok=True)
        check_tenant_directory(tenants)
        tenant_lock = Lock()
        initialized = set()
        tenant_stores = {}
    else:
        path = None if postgres_dsn else Path(database).resolve()
    base = public_url.rstrip("/")
    parsed_url = urlsplit(base)
    if local_readonly and portal_reader:
        raise ValueError("Choose local preview or portal-reader mode.")
    if websocket_revisions and not (portal_reader or local_readonly):
        raise ValueError("WebSocket revisions require portal-reader or local preview mode.")
    if not (local_readonly or portal_reader) and raft_config is None and member_mode is None and identity_provider is None:
        raise ValueError("Configure Raft sign-in before starting the shared board.")
    if not (local_readonly or marketplace) and (
        not portal_upstream_token or portal_upstream_token.strip() != portal_upstream_token
    ):
        raise ValueError("Set TASKS_PORTAL_UPSTREAM_TOKEN to the app-specific portal credential.")
    if local_readonly and parsed_url.hostname not in ("localhost", LOCAL_ADDRESS, "::1"):
        raise ValueError("Local preview requires a loopback URL.")
    if not local_readonly and parsed_url.scheme != "https":
        raise ValueError("The shared board requires an HTTPS public URL.")
    origin = f"{parsed_url.scheme}://{parsed_url.netloc}"
    prefix = parsed_url.path.rstrip("/")
    branding = branding if branding is not None else site_branding.SiteBranding()
    app = Flask(__name__, static_folder=None)
    app.url_map.converters["board_page"] = BoardPage
    app.config["MAX_CONTENT_LENGTH"] = profiles.MAX_AVATAR_BYTES * 2
    app.config["MAX_FORM_MEMORY_SIZE"] = profiles.MAX_AVATAR_BYTES + 8192
    release_source = CHECKOUT or PACKAGE

    # Start before authentication. Flask runs the response hooks in reverse order,
    # so this measures app processing through those hooks, before sending the body.
    @app.before_request
    def start_request_timer():
        rule = request.url_rule
        if rule is not None and not rule.websocket and request.method in slow_requests.WEB_METHODS:
            g.request_started_ns = perf_counter_ns()
            if (runtime_stage_probe is not None and request.method == "POST"
                    and request.endpoint == runtime_stage_sample.ENDPOINT):
                g.runtime_stage_timing = runtime_stage_probe.start(g.request_started_ns)

    @app.after_request
    def finish_request_timer(response):
        started_ns = g.pop("request_started_ns", None)
        if started_ns is None:
            return response
        ended_ns = perf_counter_ns()
        if report_probe is not None and response.status_code == 200:
            if timing := g.pop("report_timing", None):
                ordinal = report_probe.accept(timing, ended_ns)
                if ordinal is not None:
                    response.headers["Cache-Control"] = "no-store"
                    response.headers["Taskboard-Sample-Ordinal"] = str(ordinal)
        if runtime_stage_probe is not None and response.status_code == 200:
            if timing := g.get("runtime_stage_timing"):
                runtime_stage_probe.accept(timing, ended_ns)
        elapsed_ms = (ended_ns - started_ns) // 1_000_000
        if request.method == "GET" and response.status_code == 200:
            endpoint = request.endpoint
            if (
                endpoint in {"task", "raft_action_task", "raft_action_reports-summary", "notification_inbox"}
                or (endpoint == "attention_notifications" and g.get("visible_request_detail"))
                or (endpoint == "report_overview" and request.args.get("summary") == "true")
            ):
                response.headers.add("Server-Timing", f"app;dur={elapsed_ms}")
        if elapsed_ms < slow_requests.MIN_APP_MS:
            return response
        record = {
            "completed_at": datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "route": request.url_rule.rule,
            "method": request.method,
            "status_class": f"{response.status_code // 100}xx",
            "app_elapsed_ms": elapsed_ms,
        }
        # The deployment publishes release metadata after the new slot starts.
        try:
            release = release_info(release_source)["commit"]
        except (OSError, RuntimeError):
            release = None
        if release is not None:
            record["release"] = release
        app.logger.warning("%s %s", slow_requests.MARKER, json.dumps(record, separators=(",", ":")))
        return response

    def select_tenant(identity, *, initialize=True):
        if not marketplace:
            return
        server = identity.server_id
        directory = tenants / server
        tenant_path = directory / "tasks.sqlite3"
        with tenant_lock:
            try:
                setup_needed = initialize and server not in initialized
                if postgres_dsn:
                    from taskboard_server.postgres_features import tenant_store

                    def initialize_board(dsn):
                        prepare_postgres(dsn, base + "/", server, marketplace=True,
                                         initial_project=initial_project, require_initial=True)

                    if setup_needed:
                        if (directory / "tasks.sqlite3").exists():
                            raise ValueError("A SQLite tenant already exists.")
                        directory.mkdir(mode=0o700, exist_ok=True)
                    check_tenant_directory(directory)
                    scoped = tenant_stores.get(server)
                    if scoped is None:
                        scoped = tenant_store(postgres_dsn, server, setup_needed,
                                              initialize_board, marketplace_marker, initial_project)
                    if setup_needed:
                        tenant_stores[server] = scoped
                        initialized.add(server)
                    g.tenant_database = scoped
                    g.tenant_server = server
                    return
                if setup_needed:
                    if not tenant_path.exists() and initial_project is None:
                        raise ValueError(projects.INITIAL_PROJECT_REQUIRED)
                    directory.mkdir(mode=0o700, exist_ok=True)
                check_tenant_directory(directory)
                if tenant_path.is_symlink():
                    raise ValueError("Use a Marketplace ledger file.")
                if setup_needed:
                    prepare(tenant_path, base + "/", server, marketplace=True,
                            initial_project=initial_project, require_initial=True)
                    initialized.add(server)
                elif not tenant_path.is_file():
                    raise ValueError("Restore the initialized Marketplace ledger.")
            except (OSError, ValueError, sqlite3.Error) as error:
                message = (projects.INITIAL_PROJECT_REQUIRED if str(error) == projects.INITIAL_PROJECT_REQUIRED
                           else "This Server's board is unavailable.")
                raise RequestError(message, 503) from error
        g.tenant_database = tenant_path
        g.tenant_server = server

    def database_path():
        if marketplace:
            if "tenant_database" not in g:
                raise RequestError("Sign in with Raft to open a Server's board.", 401)
            return g.tenant_database
        return path

    def retry_provider_photo(identity):
        select_tenant(identity)
        with tasks_storage.changes(db()) as connection:
            profiles.retry_provider_photo(connection, identity)
            if identity.kind == "human" and raft_config.get("human_session_installation_id"):
                profiles.signed_in(
                    connection, identity, picture_source=raft.profile_photo_url(identity.picture),
                    load_picture=raft.profile_photo,
                )

    if validate_retained:
        from taskboard_server import retained_guard
        retained_guard.require(not (github_reader or webhook_secrets or attachment_storage or demo_review_config
                                    or codex_snapshot_uploader
                                    or codex_snapshot_upload_sources or external_agent_manager
                                    or external_agent_auth), "unsupported policy feature")
        check_policy = partial(
            retained_guard.compare_policy,
            retained_policy, admin=project_admin_subject, creation=creation_default_subject or None,
            roster=project_roster, tailnet=personal_agent_tailnet_subject,
            codex=personal_codex_pilot, enrollments=runtime_enrollments, merge=github_merge_projects,
            extensions=project_extensions, peer_reviews=peer_review_advisory_projects,
            coverage=stats_github_coverage_projects, decision_edits=decision_answer_edits,
            local_reads=local_dri_delivery_reads, usage=api_usage, queue=release_queue_ticket,
            measurement=watcher_measurement_ticket,
            agent_usage_snapshot=agent_usage_snapshot, codex_usage=codex_usage,
        )
        check_policy()

    def check_before_sessions():
        if notification_guard is not None:
            notification_guard.early(path, postgres_dsn)
        # Login constructors can initialize durable sessions before board preparation.
        # Retain the transactional recheck below even after this early inspection.
        if schema_operation is None and not (marketplace or local_readonly):
            expected = kh.schema()
            if expected is not None:
                if path is not None:
                    kh.need(path.is_file())
                engine = postgres_engine(postgres_dsn) if postgres_dsn else sqlite_engine(path, readonly=True)
                try:
                    with engine.connect() as connection:
                        kh.require(connection.connection.driver_connection, expected)
                finally:
                    engine.dispose()

    check_before_sessions()
    raft = None
    uses_raft_auth = bool(raft_config and identity_provider is None)
    if uses_raft_auth and schema_operation is None:
        if validate_retained:
            raft_config = dict(raft_config, retained_sessions=retained_guard.pins(validate_retained, path, raft_config))
        raft = RaftAuth(app, public_origin=base, on_verified_sign_in=retry_provider_photo,
                        marketplace=marketplace, **raft_config)
        identity_provider = raft.identity

    trace = None
    if raft and not marketplace and not member_mode:
        trace = ongoing_trace.configure(
            dev_ongoing_trace, base, raft_config["server_id"], lambda: release_info(release_source)["commit"],
        )

    member_login = None
    issuer = None
    if member_mode is not None:
        provider = login_provider if login_provider is not None else oidc_auth.provider(**oidc_config)
        issuer = external_issuer(provider.issuer) if member_mode == "external" else provider.issuer

        def resolve_member(subject):
            return oidc_members.member(db(), issuer, subject)

        def admit_member(identity, adapter):
            actor = resolve_member(identity.subject)
            if actor is None:
                return False
            photo = adapter.profile_photo(actor, identity.picture) if member_mode == "oidc" else None
            with tasks_storage.changes(db()) as connection:
                return oidc_members.admit(connection, issuer, identity.subject, identity.name, photo=photo)

        if schema_operation is None:
            member_login = BrowserLogin(app, base, provider=provider, mode=member_mode,
                                        admit=admit_member, resolve=resolve_member)
    def prepare_features(connection):
        for project in project_extensions:
            for extension in watcher_identity.configured(project, project_extensions).values():
                watcher_identity.register(connection, project, extension)
        if personal_codex_pilot:
            for statement in personal_codex.SCHEMA:
                connection.execute(statement)
        if personal_api_enabled:
            connection.execute(personal_agents.SCHEMA)
            connection.execute(personal_agents.CLI_SCHEMA)
        if external_agent_auth:
            connection.execute(external_agents.SCHEMA)
        if github_wait_watcher_project is not None:
            for statement in github_wait_watcher.SCHEMA:
                connection.execute(statement)
        if external_agent_pilot:
            connection.execute(wake_reports.SCHEMA)

    def reference_schema(connection):
        connection.execute(CREATE_SETTINGS)
        connection.execute(assignee_watches.TABLE)
        for statement in watches.SCHEMA:
            connection.execute(statement)
        connection.execute(INTAKE_ERRORS)
        prepare_ledger(connection, None, None, oidc_issuer=issuer)
        owner_grants.install(connection)
        admin_grants.install(connection)
        publishing_instructions.install(connection)
        review_receipts.install(connection)
        connection.execute(ticket_fields.SCHEMA)
        connection.execute(watches.TICKET_TABLE)
        connection.execute(watches.GOAL_WATCH_SCHEMA)
        connection.execute(wake_subscriptions.SCHEMA)
        connection.execute(watches.REFERENCE_SCHEMA)
        connection.execute(watches.LINK_EXCLUSIONS_SCHEMA)
        connection.execute(workers.SCHEMA[0])
        connection.execute(checklist.CREATE)
        connection.execute(CREATE_QUEUE)
        connection.execute(DECISION_REMINDER_SCHEMA)
        for statement in RECHECK_TABLES.values():
            connection.execute(statement)
        connection.execute(tasks_recurring.RETIREMENT_SCHEMA[0])
        connection.execute(ATTENTION_SCHEMA)
        connection.execute(ATTENTION_WAIT_SCHEMA)
        connection.execute(rollout_storage.CREATE)
        connection.execute(tasks_fyi.SCHEMA)
        if attachment_storage is not None:
            attachment_schema.install(connection)
        if browser_push_config is not None:
            push_schema.install(connection, None)
        prepare_features(connection)

    def validate_retained_board():
        check = retained_guard.validator(validate_retained, raft_config, base, project_extensions,
                                         browser_push_config, personal_codex_pilot, runtime_enrollments)
        return startup_schema.validate(
            path, None, reference_schema, exhaustive=False, retained=check, history=notification_guard,
            public_url=base + "/", server_id=raft_config["server_id"], issuer=issuer,
        )

    require_current = (schema_operation is None and not local_readonly and not marketplace
                       and os.environ.get("TASKS_REQUIRE_CURRENT_SCHEMA") == "1")
    if require_current and validate_retained:
        raise ValueError("A managed app upgrade cannot use a retained schema.")

    def prepare_board(dsn):
        server = raft_config["server_id"] if raft_config else None
        bindings = {"history": notification_guard, "public_url": base + "/", "server_id": server, "issuer": issuer}

        def prepare_optional_features(connection):
            prepare_features(tasks_storage.Postgres(connection=connection) if dsn else connection)

        if validate_retained:
            return validate_retained_board()
        if require_current:
            from taskboard_server.migrate import application_head

            report = startup_schema.validate(path, dsn, reference_schema, **bindings)
            if report["recorded_revision"] != application_head():
                raise ValueError("Complete the application upgrade before starting workers.")
            return report
        if schema_operation == "check-upgrade":
            # Explicit upgrade can extend verified checklist and worker layouts. Normal
            # check, serving and post-upgrade validation still require the full layout.
            return startup_schema.validate(path, dsn, reference_schema, upgrade_preflight=True, **bindings)
        if schema_operation == "check" or (schema_operation is None and schema_startup == "validate-only"):
            return startup_schema.validate(path, dsn, reference_schema, exhaustive=schema_operation == "check", **bindings)

        automatic = schema_operation is None and not (local_readonly or marketplace)
        required = startup_schema.reference_columns(reference_schema) if schema_operation == "upgrade" else None

        def verify_upgrade(connection):
            report = startup_schema.validate_connection(connection, required, post=True, **bindings)
            return {**report, "applied_revision": report["recorded_revision"]}

        verify = verify_upgrade if required is not None else None
        if dsn:
            return prepare_postgres(dsn, base + "/", server, member_schema=kh.schema(), history=notification_guard, oidc_issuer=issuer, initial_project=initial_project,
                                    require_initial=True, finish=prepare_optional_features, verify=verify, attachments=attachment_storage is not None,
                                    push_enabled=browser_push_config is not None, explicit_upgrade=schema_operation == "upgrade", app_from=app_from, automatic=automatic)
        timing = SQLiteStartupTiming() if not local_readonly and schema_operation is None else None
        with timing.report(app.logger) if timing is not None else nullcontext():
            return prepare(path, base + "/", server, member_schema=kh.schema(), history=notification_guard, oidc_issuer=issuer, initial_project=initial_project,
                           require_initial=not local_readonly, legacy_preview=local_readonly, timing=timing,
                           finish=prepare_optional_features, verify=verify, attachments=attachment_storage is not None,
                           push_enabled=browser_push_config is not None, explicit_upgrade=schema_operation == "upgrade", app_from=app_from, automatic=automatic)

    if validate_retained:
        retained_guard.require(raft is not None, "session profile")

        def check_worker():
            check_policy()
            check_before_sessions()
            pins = retained_guard.pins(validate_retained, path, raft_config)
            raft.validate_retained_sessions(pins)
            validate_retained_board()

        app.extensions["retained_policy_check"] = check_worker

    if require_current:
        app.extensions["current_schema_check"] = lambda: prepare_board(postgres_dsn)

    push_sign_in = member_mode == "oidc" or (uses_raft_auth and raft_config.get("server_id"))
    if browser_push_config is not None and (local_readonly or marketplace or not push_sign_in):
        raise ValueError("Browser push requires a single shared board with OpenID Connect or fixed-server Raft sign-in.")
    if schema_operation is not None:
        return prepare_board(postgres_dsn)
    if postgres_runtime is not None:
        if websocket_revisions:
            # Fail closed before forking. Only workers may open a pool.
            if require_current:
                prepare_board(postgres_dsn)

            def initialize_worker():
                if require_current:
                    postgres_runtime.attempt(prepare_board)
                else:
                    postgres_runtime.initialize(prepare_board, app.logger)

            app.extensions["postgres_worker"] = initialize_worker
            app.extensions["postgres_stop"] = postgres_runtime.close
        elif require_current:
            postgres_runtime.attempt(prepare_board)
        else:
            postgres_runtime.initialize(prepare_board, app.logger)
    elif not marketplace and not local_readonly:
        prepare_board(postgres_dsn)

    def override_feedback(code, message, override, *, field=None):
        actor = g.get("actor")
        reasoned = override == "force" or (actor is not None and actor["kind"] == "agent")
        return action_feedback("advisory", code, message, field=field, override=override, reasoned=reasoned)

    @app.errorhandler(RequestError)
    def invalid(error):
        payload = {"error": str(error)}
        if isinstance(error, (AskAlreadyPending, PeerContentConfirmationRequired, AdvisoryReasonRequired, done_evidence.Advisory)):
            code = getattr(error, "code", "ADVISORY_REASON_REQUIRED")
            payload.update(code=code, feedback=override_feedback(
                code, str(error), getattr(error, "override", "force"),
            ))
            return jsonify(payload), error.status
        if (isinstance(error, ProjectManagerOnly) and request.endpoint == error.signed_endpoint
                and not g.get("personal_agent_api")):
            payload["error"] = {"code": "MANAGER_ONLY", "message": str(error)}
        elif isinstance(error, WaitCycleConflict):
            payload.update(code="WAIT_DEPENDENCY_CYCLE", path=error.path, escalation=error.escalation)
            if error.escalation and (request.endpoint or "").startswith("raft_action_"):
                target = error.escalation["prerequisite_ticket"]
                source_event = error.escalation["source_event"]
                command = f"tasks --shared escalate-wait-cycle {error.path[0]} --prerequisite-ticket {target} --source-event {source_event}"
                payload["hint"] = f"{error} Ask the project owner with {command}."
        if signed_write_feedback():
            code = payload["error"]["code"] if isinstance(payload["error"], dict) else payload.get("code")
            payload["feedback"] = action_feedback(
                "error", code or ACTION_ERROR_CODES.get(error.status, "REQUEST_REJECTED"), str(error),
            )
        return jsonify(payload), error.status

    if postgres_dsn:
        from psycopg import Error as PostgresError

        def database_unavailable(*, unknown=False):
            headers = {"Cache-Control": "no-store"}
            if unknown:
                return jsonify(code="POSTGRES_WRITE_OUTCOME_UNKNOWN", error=(
                    "PostgreSQL disconnected and the write outcome is unknown. "
                    "Check the saved ticket or receipt before trying the write again."
                )), 503, headers
            headers["Retry-After"] = "2"
            return jsonify(code="POSTGRES_UNAVAILABLE",
                           error="The Taskboard database is temporarily unavailable."), 503, headers

        @app.errorhandler(tasks_storage.PostgresUnavailable)
        def postgres_unavailable(_error):
            return database_unavailable()

        @app.errorhandler(tasks_storage.PostgresCommitUnknown)
        def postgres_commit_unknown(_error):
            return database_unavailable(unknown=True)

        @app.errorhandler(PostgresError)
        def postgres_error(error):
            leased = g.get("database")
            if tasks_storage.postgres_disconnected(error, leased.connection if leased is not None else None):
                return database_unavailable(unknown=request.method not in ("GET", "HEAD", "OPTIONS"))
            return app.handle_exception(error)

    @app.errorhandler(ledger.DuplicateSource)
    def duplicate_source_warning(error):
        code = "DUPLICATE_SOURCE"
        return jsonify(error=str(error), code=code, matching_keys=error.keys,
                       feedback=action_feedback("advisory", code, str(error), field="url")), 409

    @app.errorhandler(ledger.TransitionConfirmationRequired)
    def transition_warning(error):
        code = "TRANSITION_CONFIRMATION_REQUIRED"
        return jsonify(error=str(error), code=code, feedback=override_feedback(code, str(error), "force")), 409

    @app.errorhandler(ledger.ParkLimitExceeded)
    def park_limit(error):
        return jsonify(error=str(error), code=error.code, max_park_hours=error.max_park_hours,
                       latest_park_at=error.latest_park_at,
                       feedback=action_feedback("error", error.code, str(error), field="defer_until")), 409

    @app.errorhandler(ledger.ParkAdvisoryConfirmationRequired)
    def park_advisory(error):
        return jsonify(error=str(error), code=error.code, suggested_latest_at=error.suggested_latest_at,
                       feedback=override_feedback(error.code, str(error), "confirm_long_park", field="defer_until")), 409

    @app.errorhandler(peer_asks.DeliveryConfirmationRequired)
    def peer_delivery_warning(error):
        code = "confirm_peer_delivery"
        return jsonify(error=str(error), code=code, feedback=override_feedback(code, str(error), "force_delivery")), 409

    @app.errorhandler(goals.ReviewAssessmentConfirmation)
    def goal_review_assessment_warning(error):
        code = "GOAL_REVIEW_ASSESSMENT_REQUIRED"
        return jsonify(error=str(error), code=code, missing_fields=error.missing_fields,
                       feedback=override_feedback(code, str(error), "force_without_assessment", field="assessment")), 409

    @app.errorhandler(ledger.TextLengthConfirmationRequired)
    def writing_warning(error):
        return jsonify(error=f"{error} Retry with force_text=true or CLI --force-text.", code=ledger.TEXT_CONFIRMATION_CODE,
                       field=error.field, limit=error.limit,
                       feedback=override_feedback(ledger.TEXT_CONFIRMATION_CODE, str(error), "force_text",
                                                  field=error.field)), 400

    @app.errorhandler(RequestEntityTooLarge)
    def large_request(_error):
        return jsonify(error="This request is too large."), 413

    @app.errorhandler(NotFound)
    def not_found(_error):
        payload = {"error": "Not found."}
        if signed_write_feedback():
            payload["feedback"] = action_feedback("error", "NOT_FOUND", payload["error"])
        return jsonify(payload), 404

    @app.teardown_appcontext
    def close_database(_error):
        db = g.pop("database", None)
        if db is not None:
            db.close()

    @app.after_request
    def response_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer" if request.path.startswith("/auth/") else "same-origin"
        if g.get("checked_document"):
            response.headers["Cache-Control"] = "no-store"
        elif request.path.startswith(("/api/v1", "/auth/")) and "Cache-Control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        if (request.endpoint == "stats" and response.status_code == 200 and response.is_json
                and (response.content_length or 0) >= 4096 and "Content-Encoding" not in response.headers):
            response.vary.add("Accept-Encoding")
            if request.accept_encodings.best_match(("gzip", "identity")) == "gzip":
                response.set_data(gzip.compress(response.get_data(), compresslevel=1, mtime=0))
                response.headers["Content-Encoding"] = "gzip"
        return response

    @app.after_request
    def record_request_usage(response):
        actor = g.get("actor")
        if not api_usage or actor is None or actor["kind"] != "agent" or not request.path.startswith("/api/v1/"):
            return response
        if request.endpoint == f"raft_action_{local_dri.DELIVERY_ACTION}":
            return response
        if request.method == "OPTIONS" or not request.endpoint or g.get("personal_agent_api") or g.get("external_agent"):
            return response
        declared = request.headers.get(tasks_api_usage.HEADER, g.get("work_ticket_context"))
        category = f"{request.method} {request.endpoint.removeprefix('raft_action_')}"
        if response.status_code < 300:
            category = g.get("usage_lookup", category)
        timing = g.get("runtime_stage_timing") if runtime_stage_probe is not None else None
        try:
            with timing.measure("response_usage") if timing is not None else nullcontext():
                with tasks_storage.changes(db()) as connection:
                    tasks_api_usage.record(connection, pacific_day(ledger.timestamp()), actor["ledger_key"],
                                           category, tasks_api_usage.references(declared))
        except Exception:
            # Diagnostics must not change a completed request or log its parameters.
            app.logger.warning("Taskboard request usage increment failed.")
        return response

    def db():
        if "database" not in g:
            if postgres_dsn:
                if local_readonly:
                    connection = app.extensions["local_preview"].acquire()
                else:
                    def acquire():
                        if postgres_runtime is not None:
                            return postgres_runtime.acquire()
                        return tasks_storage.Postgres(database_path() if marketplace else postgres_dsn)

                    if g.get("report_timing") is not None:
                        from taskboard_server.summary_sql import traced_postgres
                        connection = traced_postgres(acquire, g.report_timing.sql)
                    else:
                        connection = acquire()
            elif report_probe is not None and g.get("report_timing") is not None:
                from taskboard_server.summary_sql import factory
                connection = tasks_storage.open_sqlite(database_path(), factory=factory(g.report_timing.sql))
            elif sqlite_runtime is not None:
                connection = sqlite_runtime.acquire()
            else:
                connection = connect(database_path())
            if marketplace and marketplace_marker(connection) != g.tenant_server:
                connection.close()
                raise RequestError("This Server's board is unavailable.", 503)
            g.database = connection
        return g.database

    push_auth = member_login if member_mode == "oidc" else raft
    push_delivery = browser_push.Delivery(app, db, push_auth, browser_push_config) if browser_push_config else None

    def personal_agent_tailnet():
        # The portal middleware authenticates the forwarding portal before Flask.
        return personal_agent_tailnet_subject and request.headers.get("X-Portal-Auth-Method") == "tailscale"

    def personal_agent_actor():
        if not personal_api_enabled or not request.path.startswith("/api/v1/"):
            return None
        authorization = request.headers.get("Authorization", "")
        scheme, _, token = authorization.partition(" ")
        bearer = scheme.lower() == "bearer" and token.startswith(personal_agents.API_TOKEN_PREFIX)
        selection = request.headers.get("X-Taskboard-Local-DRI")
        if selection is not None:
            if not bearer:
                raise RequestError("Approve a Personal Agents CLI sign-in before selecting a Local DRI.", 401)
            if (request.endpoint not in {"project_notification_log", "project_create", "project_owners",
                                         "project_ring1", "report_agent_usage", "task_needs_you"}
                    and not request.path.startswith("/api/v1/raft/")):
                raise RequestError("Use the signed Local DRI workflow actions.", 403)
        tailnet_requested = not authorization and request.headers.get("X-Taskboard-Personal-Agent") == "1"
        if not (bearer or tailnet_requested):
            return None
        instructions_read = (
            bearer and request.endpoint == "personal_agent_instructions" and request.method in ("GET", "HEAD")
        )
        if (not instructions_read
                and request.path.startswith(("/api/v1/personal-agents/", "/api/v1/personal-codex/"))):
            raise RequestError("Use the signed-in browser for setup.", 403)
        if tailnet_requested:
            if not personal_agent_tailnet():
                raise RequestError("Sign in to continue on this network.", 401)
            if request.path.startswith("/api/v1/account/"):
                raise RequestError("Sign in to open private account data.", 403)
            if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("Origin") != origin:
                raise RequestError("Send changes from the board origin.", 403)
            actor = db().execute(
                f"SELECT {profiles.FIELDS} FROM board_principals WHERE server_id = ? AND subject = ? AND kind = 'human'",
                (raft_config["server_id"], personal_agent_tailnet_subject),
            ).fetchone()
            if actor is None:
                raise RequestError("The configured Personal Agents profile is unavailable.", 401)
            g.personal_agent_api = "tailnet"
            return actor
        connection = personal_agents.authorized_connection(db(), token)
        identity = raft.identity_for_session(connection["browser_session"]) if connection is not None else None
        if identity is None and raft.identity_temporarily_unavailable():
            raise RequestError("Raft sign-in verification is temporarily unavailable.", 503)
        if identity is None or identity.kind != "human":
            raise RequestError("A valid Personal Agents connection is required.", 401)
        actor = profiles.for_identity(db(), identity)
        if actor is None or actor["ledger_key"] != connection["owner"]:
            raise RequestError("A valid Personal Agents connection is required.", 401)
        g.personal_agent_api = "login_required"
        if selection is not None:
            profile = local_dri.registration(db(), selection)
            if (profile is None or profile["owner"] != actor["ledger_key"]
                    or ring1.dri_removed(db(), profile["project"], selection)):
                raise NotFound()
            g.local_dri = profile
            return profiles.get(db(), profile["actor"])
        return actor

    def current_actor(kind=None, *, write=False, required=False, sync_profile=True):
        if write and (request.headers.get("Origin") not in (None, origin)):
            raise RequestError("Send changes from the board origin.", 403)
        if local_readonly:
            if kind or write or required:
                raise RequestError("Sign in to a shared board to perform this action.", 403)
            return None
        if member_login is not None:
            if "actor" not in g:
                g.actor = member_login.actor()
            if g.actor is None:
                label = " with OpenID Connect" if member_mode == "oidc" else ""
                raise RequestError(f"Sign in{label} to perform this action.", 401)
            if kind and g.actor["kind"] != kind:
                raise RequestError(f"This action requires a signed-in {kind}.", 403)
            return g.actor
        if "actor" not in g and (actor := personal_agent_actor()) is not None:
            g.actor = actor
        if "actor" not in g:
            identity = identity_provider() if identity_provider is not None else None
            if identity is None:
                if raft is not None and (request.endpoint or "").startswith("raft_action_"):
                    if (binding_error := raft.client_binding_error()) is not None:
                        abort(binding_error)
                    if request.method == "GET" and raft.identity_temporarily_unavailable():
                        raise RequestError("Raft sign-in verification is temporarily unavailable.", 503)
                if portal_reader and not (kind or write or required):
                    return None
                if identity_provider is None:
                    raise RequestError("A verified identity is required for this action.", 403)
                raise RequestError("Sign in with Raft to perform this action.", 401)
            if not sync_profile and kind and identity.kind != kind:
                raise RequestError(f"This action requires a signed-in Raft {kind}.", 403)
            select_tenant(identity, initialize=sync_profile)
            can_sync_profile = sync_profile and not (raft and raft.identity_uses_saved_profile())
            if not can_sync_profile or request.endpoint in SAVED_PROFILE_READS:
                actor = profiles.for_identity(db(), identity)
                if actor is not None:
                    g.actor = actor
                elif not can_sync_profile:
                    raise NotFound()
            # Keep first-use provisioning for verified identities without a saved profile.
            # Existing profiles on these reads can refresh through /api/v1/session.
            if "actor" not in g:
                picture = raft.profile_photo_url(identity.picture) if raft else None
                with tasks_storage.changes(db()) as connection:
                    g.actor = profiles.signed_in(connection, identity, picture_source=picture,
                                                 load_picture=raft.profile_photo if raft else None)
        if kind and g.actor["kind"] != kind:
            raise RequestError(f"This action requires a signed-in Raft {kind}.", 403)
        return g.actor

    external_agent_ingress = {"claim_external_agent", "external_agent_action"}

    @app.before_request
    def keep_external_bearers_scoped():
        scheme, _, value = request.headers.get("Authorization", "").partition(" ")
        if (scheme.lower() == "bearer" and value.startswith(external_agents.BEARER_PREFIX)
                and request.endpoint != "external_agent_action"):
            raise RequestError("Use this external agent credential on its signed action endpoint.", 401)

    if marketplace or member_login is not None:
        @app.before_request
        def require_board_identity():
            if external_agent_auth and request.endpoint in external_agent_ingress:
                return
            if request.endpoint in public_knowledge.PUBLIC_ENDPOINTS:
                return
            if request.endpoint == "report_presence":
                return  # The heartbeat uses its own origin and human-session check.
            if request.endpoint == f"raft_action_{local_dri.DELIVERY_ACTION}":
                return  # The read verifies identity without synchronizing the profile.
            if request.endpoint == "decision_receipt":
                current_actor("human", sync_profile=False)
            elif request.path.startswith("/api/v1/") and request.endpoint not in (
                ("session", "frontend_build", "github_webhook") if member_login is not None else ("session",)
            ):
                current_actor(write=request.method not in ("GET", "HEAD", "OPTIONS"), required=True)

    def actor_key():
        actor = g.get("actor")
        # Tailnet ingress has a configured default identity, not a per-person sign-in.
        return actor["ledger_key"] if actor is not None and g.get("personal_agent_api") != "tailnet" else None

    def require_visible_project(connection, project):
        if (external := g.get("external_agent")) is not None and project != external["project"]:
            raise NotFound()
        if tasks_storage.has_table(connection, "project_ring1") and not ring1.visible(connection, project, actor_key()):
            raise NotFound()

    def project_for_task(connection, number):
        field = "project_prefix"
        if local_readonly and "project_prefix" not in tasks_storage.table_columns(connection, "tasks"):
            field = "'T' AS project_prefix"
        row = connection.execute(f"SELECT {field} FROM tasks WHERE id = ?", (number,)).fetchone()
        return row["project_prefix"] if row is not None else None

    def require_visible_task(connection, number):
        project = project_for_task(connection, number)
        if project is not None:
            require_visible_project(connection, project)
        return project

    def require_editable_archive_state(connection, number, *, project=None):
        require_active_project(connection, project if project is not None else project_for_task(connection, number))
        try:
            knowledge_records.require_unarchived(connection, number)
        except ValueError as error:
            raise RequestError(str(error), 409) from error

    def require_active_project(connection, project):
        if project is not None and projects.archived_at(connection, project) is not None:
            raise RequestError("Restore this project before changing its work.", 409)

    def require_same_ring(connection, project, related):
        if project is not None and related is not None and ring1.crosses_private_boundary(connection, project, related):
            raise RequestError("Keep links between Ring 1 records within their project.", 409)

    def require_ring_member(connection, project, principal):
        if ring1.dri_removed(connection, project, principal):
            raise RequestError("Choose a current project member.", 404)
        if ring1.private(connection, project) and not ring1.visible(connection, project, principal):
            raise RequestError("Choose a verified member of this Ring 1 project.", 404)

    def query(connection=None):
        return BoardQueries(
            connection if connection is not None else db(), base, local_links=local_readonly, project_roster=project_roster, principal=actor_key(),
            standing_exploration=agent_guidance["standing-exploration"], source_icon_rules=source_icon_rules,
            public_reader=portal_reader and g.get("actor") is None, evidence_readers=evidence_readers,
        )

    if webhook_secrets:
        @app.post("/api/v1/github/webhooks/<project>")
        def github_webhook(project):
            secret = webhook_secrets.get(project)
            if secret is None or ring1.private(db(), project):
                raise NotFound()
            body = request.get_data()
            if not github_webhooks.authenticated(secret, body, request.headers.get("X-Hub-Signature-256", "")):
                raise RequestError("Could not authenticate this GitHub delivery.", 403)
            try:
                match = github_webhooks.target(
                    request.headers.get("X-GitHub-Event"), request.get_json(silent=True),
                    project_extensions[project][extensions.EVENTS].repository,
                )
                if match is None:
                    return jsonify(queued=0)
                delivery = github_webhooks.delivery_id(request.headers.get("X-GitHub-Delivery", ""))
                url, exact = match
                count = github_webhooks.enqueue(db(), project, delivery, url, exact=exact, timestamp=ledger.timestamp())
            except PermissionError as error:
                raise RequestError(str(error), 403) from error
            except LookupError as error:
                raise NotFound() from error
            except ValueError as error:
                raise RequestError(str(error)) from error
            if count is None:
                return jsonify(duplicate=True, queued=0)
            return jsonify(duplicate=False, queued=count), 202

    def json_body(allowed, *, writing=False):
        data = request.get_json(silent=True)
        if writing:
            allowed = allowed | {"force_text"}
        allowed = allowed | advisory_reason_fields(allowed).keys()
        if not isinstance(data, dict) or data.keys() - allowed:
            raise RequestError("Send a JSON object with the documented fields.")
        if writing:
            force_text(data)
        return validate_advisory_reasons(data, g.get("actor"))

    def writing_recommendation(data):
        params = request.view_args or {}
        selected = params.get("project") or data.get("project")
        reference = params.get("number") or data.get("id")
        try:
            if reference is not None and not selected:
                task = ledger.find_task(db(), projects.resolve(db(), reference))
                selected = projects.row_project(task) if task is not None else None
            if selected:
                selected = projects.prefix(selected)
            elif local := g.get("local_dri"):
                selected = local["project"]
            else:
                selected = projects.default_project(db())
        except (LookupError, ValueError):
            return ledger.TEXT_RECOMMENDATION
        if not ring1.visible(db(), selected, actor_key()):
            return ledger.TEXT_RECOMMENDATION
        return workflow_settings.effective(db(), selected)["writing_recommendation"]

    def writing_text(data, field, *, optional=False):
        return parse_writing_text(data, field, optional=optional, recommendation=writing_recommendation(data))

    def activity_text(data, command, *, auto_headline=False):
        return parse_activity_text(data, command, recommendation=writing_recommendation(data),
                                   auto_headline=auto_headline)

    def require_person(key, kind=None, task_id=None, *, project=None):
        person = profiles.get(db(), key)
        if person is None or key.startswith("watcher:") or (kind is not None and person["kind"] != kind):
            raise RequestError("Choose a known assignee who has signed in to this board.", 404)
        if task_id is not None:
            project = require_visible_task(db(), task_id)
        if project is not None:
            require_ring_member(db(), project, person["ledger_key"])
            if person["kind"] == "agent" and not project_agent(person, project):
                raise RequestError("Choose an agent from this project's roster.")
        return person["ledger_key"]

    def movable_ticket(reference, *, knowledge, goal, peer_request):
        return not (
            knowledge or goal or peer_request or (not marketplace and reference == release_queue_ticket)
        )

    def move_assignment_allowed(connection, owner, destination):
        person = profiles.get(connection, owner)
        return person is None or (
            ring1.visible(connection, destination, owner)
            and (person["kind"] != "agent" or project_agent(person, destination))
        )

    def move_destinations(connection, task, actor, project):
        return [
            dict(row) for row in connection.execute(
                f"""SELECT prefix, title FROM projects WHERE prefix IN ({projects.MANAGED_BY})
                    AND prefix <> ? AND {projects.active_sql('projects.prefix')} ORDER BY title, prefix""",
                (actor, actor, project),
            )
            if (not ring1.private(connection, project) and not ring1.private(connection, row["prefix"])
                and move_assignment_allowed(connection, task["dri"], row["prefix"]))
        ]

    def project_filter(data, *, use_default=False):
        value = text(data, "project", optional=True, maximum=8)
        if value is None and (local := g.get("local_dri")) is not None:
            value = local["project"]
        if value is None and use_default:
            value = projects.default_project(db())
        if value is None:
            return None
        try:
            project = projects.prefix(value)
            require_visible_project(db(), project)
            return projects.require(db(), project)
        except RequestError:
            raise
        except ValueError as error:
            raise RequestError(str(error)) from error
        except LookupError as error:
            raise RequestError(str(error), 404) from error

    def agent_wake_subscriptions(actor, data, *, write):
        project = project_filter(data, use_default=True)
        owner = actor["ledger_key"]
        if project == projects.DEFAULT and project_roster is not None and actor["subject"] not in project_roster:
            raise RequestError("This action requires an agent from the project roster.", 403)
        if ring1.private(db(), project):
            raise NotFound()
        if not write:
            return {"project": project, "subscriptions": wake_subscriptions.subscriptions(db(), project, owner)}
        event_type = text(data, "event_type", maximum=64)
        conflict = event_type.startswith(wake_subscriptions.CONFLICT)
        if not conflict and event_type not in (wake_subscriptions.OWNED_READY, wake_subscriptions.GOAL_OCCURRENCES):
            raise RequestError("Choose owned-ready, goal-occurrences or pull-conflict:TICKET.")
        if event_type == wake_subscriptions.GOAL_OCCURRENCES and project not in wake_subscriptions.MANAGED_READY_PROJECTS:
            raise RequestError("Goal occurrence delivery is available in Project T and Tiny LLM.", 403)
        enabled = data["enabled"]
        if enabled not in ("true", "false"):
            raise RequestError("enabled must be true or false.")
        with tasks_storage.write(db()) as connection:
            if conflict:
                ticket = event_type.removeprefix(wake_subscriptions.CONFLICT)
                number = task_number(ticket)
                task = ledger.find_task(connection, number)
                if task is None or projects.row_reference(task) != ticket or projects.row_project(task) != project:
                    raise NotFound()
                if enabled == "true":
                    require_active_project(connection, project)
                    if not watches.watches_task(connection, owner, number):
                        raise RequestError("Watch this ticket before subscribing to PR conflicts.")
                changed = wake_subscriptions.set_conflict(connection, project, owner, ticket, enabled == "true")
            else:
                changed = wake_subscriptions.set_subscription(connection, project, owner, event_type, enabled == "true")
            if changed:
                ledger.bump_revision(connection, project)
                audit.record(connection, scope="private", actor=owner, operation="set-wake-subscription",
                             record_type="wake_subscription", record_id=f"{project}/{event_type}", at=ledger.timestamp())
            saved = wake_subscriptions.subscriptions(connection, project, owner)
        return {"project": project, "subscriptions": saved, "receipt": f"{project} · Wake subscriptions updated"}

    def watcher_cue_pauses(owner, data, *, write):
        if not write:
            pauses = cue_pauses.active(db(), owner, ledger.timestamp())
            acknowledgments = cue_pauses.acknowledged(db(), owner)
            status = agent_delivery.status(db(), {"agent_id": owner}, can_edit=False, own_diagnostics=True,
                                           now=datetime.fromisoformat(ledger.timestamp()))
            return {
                "app_delivery": {k: status[k] for k in ("delivery", "runtime", "recovery", "backlog") if k in status},
                "items": [cue_pauses.item(row) for row in pauses if ring1.visible(db(), row["project_prefix"], owner)],
                "acknowledged_stalled": {projects.row_reference(row): row["source_event_id"] for row in acknowledgments
                                         if ring1.visible(db(), row["project_prefix"], owner)},
            }

        number = task_number(data["id"])
        kind = text(data, "kind", maximum=8)
        # Earlier clients pause without a source event. Bind new ticket controls on both save and clear.
        event = data.get("event")
        if "event" in data and (kind != "stalled" or not isinstance(event, str)
                                or not re.fullmatch(r"[1-9][0-9]{0,18}", event)):
            raise RequestError("Use the current event number for a stalled reminder.")
        if kind not in {"goal", "stalled", "explore"}:
            raise RequestError("Choose explore, goal or stalled.")
        until, minutes = data.get("until"), data.get("minutes")
        reason = text(data, "reason", optional=True)
        setting = until is not None or minutes is not None
        if setting != bool(reason):
            raise RequestError("Supply both an expiry and a reason when pausing this cue.")
        if minutes is not None and (until is not None or not re.fullmatch(r"[1-9][0-9]{0,8}", minutes)):
            raise RequestError("Choose either a positive number of minutes or one UTC expiry.")
        if until is not None:
            try:
                until = tasks_recurring.utc_text(tasks_recurring.utc(until))
            except ValueError as error:
                raise RequestError(str(error)) from error
        with tasks_storage.write(db()) as connection:
            project = require_visible_task(connection, number)
            task = ledger.find_task(connection, number)
            if task is None or task["dri"] != owner:
                raise RequestError("Choose a ticket you own.", 403)
            if event is not None and (task["state"] != "in_progress" or task["event_id"] != int(event)):
                raise RequestError("This step changed. Reopen the ticket before changing its reminders.", 409)
            now = ledger.timestamp()
            if minutes is not None:
                until = tasks_recurring.utc_text(datetime.fromisoformat(now) + timedelta(minutes=int(minutes)))
            if setting:
                if until <= now:
                    raise RequestError("Choose a future expiry.")
                if kind in {"goal", "explore"} and (task["state"] == "done" or not ledger.task_goal_kind(connection, number)):
                    raise RequestError("Choose an active goal you own.")
                if kind == "stalled":
                    if task["state"] != "in_progress":
                        raise RequestError("Choose an In progress ticket you own.")
                    latest = tasks_recurring.utc_text(datetime.fromisoformat(now) + timedelta(minutes=10))
                    if until > latest:
                        raise RequestError("Pause a stalled cue for at most 10 minutes. Park the ticket for a longer deferral.")
            cue_pauses.save(connection, number, owner, kind, reason, until)
            ledger.bump_revision(connection, project)
            ticket = projects.row_reference(task)
            return {"ticket": ticket, "kind": kind, "reason": reason, "until": until,
                    "receipt": f"{ticket} · {kind.capitalize()} cue pause {'saved' if until else 'cleared'}"}

    def acknowledge_stalled_cue(owner, data):
        number = task_number(data["id"])
        event = text(data, "event", maximum=18)
        if not re.fullmatch(r"[1-9][0-9]*", event):
            raise RequestError("Provide the event number shown in the stalled cue.")
        with tasks_storage.write(db()) as connection:
            project = require_visible_task(connection, number)
            task = ledger.find_task(connection, number)
            if task is None or task["dri"] != owner:
                raise RequestError("Choose a ticket you own.", 403)
            if task["state"] != "in_progress" or task["event_id"] != int(event):
                raise RequestError("This stalled cue is no longer current. Recheck the ticket.", 409)
            now = ledger.timestamp()
            prior = connection.execute(
                """SELECT source_event_id, acknowledged_at FROM stalled_cue_acknowledgments
                   WHERE task_id = ? AND owner = ?""", (number, owner),
            ).fetchone()
            changed = bool(prior and wake_members.acknowledge_stalled(
                connection, owner, number, prior["source_event_id"], prior["acknowledged_at"],
            ))
            cue_pauses.acknowledge(connection, number, owner, int(event), now)
            changed |= wake_members.acknowledge_stalled(connection, owner, number, int(event), now)
            if changed:
                ledger.bump_revision(connection, project)
            return {"receipt": f"{projects.row_reference(task)} · Stalled cue for event {event} acknowledged"}

    def project_channel(actor, project, data=None):
        if ring1.private(db(), project):
            raise NotFound()
        if not projects.manages(db(), project, actor["ledger_key"]):
            raise ProjectManagerOnly("Only this project's manager can access its Raft channel setting.", "raft-channel-show")
        server = g.tenant_server if marketplace else (raft_config or {}).get("server_id")
        if data is None:
            return raft_channels.describe(raft_channel_lookup, server, project, raft_channels.saved_channel(db(), project))

        if "channel_id" not in data:
            raise RequestError("Supply a channel ID or an empty value to clear it.")
        channel_id = None if data["channel_id"] == "" else text(data, "channel_id", maximum=36)
        if channel_id is not None:
            try:
                channel_id = raft_channels.normalize(channel_id)
            except ValueError:
                raise RequestError("Choose a stable Raft channel ID.") from None
            result = raft_channels.describe(raft_channel_lookup, server, project, channel_id)
            if result["channel"] is None:
                raise RequestError("Raft could not verify a permitted channel for this project.", 503)
        else:
            result = raft_channels.describe(raft_channel_lookup, server, project, None)

        with tasks_storage.changes(db()) as connection:
            before = connection.total_changes
            raft_channels.save(connection, project, channel_id)
            if connection.total_changes != before:
                audit.record(connection, scope="private", actor=actor["ledger_key"], operation="set-raft-channel",
                             record_type="project", record_id=project, at=ledger.timestamp())
                ledger.bump_revision(connection, project)
        return {**result, "receipt": "Raft channel saved." if channel_id else "Raft channel cleared."}

    def project_scope(data, *, use_default=True):
        scope = text(data, "scope", optional=True, maximum=3)
        if scope is None:
            return project_filter(data, use_default=use_default)
        if scope != "all" or data.get("project") is not None:
            raise RequestError("Choose one project prefix or scope=all.")
        return None

    def tag_filter(data, *, optional=True):
        tag = text(data, "tag", optional=optional, maximum=32)
        if tag is None:
            return None
        try:
            return ledger.tag_name(tag)
        except ValueError as error:
            raise RequestError(str(error)) from error

    def task_number(value):
        try:
            project = projects.identifier(value)[0]
            require_visible_project(db(), project)
            number = projects.resolve(db(), value)
            if tasks_storage.has_table(db(), "project_ring1"):
                require_visible_task(db(), number)
            return number
        except RequestError:
            raise
        except ValueError as error:
            raise RequestError(str(error)) from error
        except LookupError as error:
            raise RequestError(str(error), 404) from error

    def reference_project(connection, reference):
        try:
            project = projects.identifier(reference)[0]
            if ring1.private(connection, project):
                require_visible_project(connection, project)
            number = projects.resolve(connection, reference)
        except (LookupError, ValueError):
            return None
        return require_visible_task(connection, number)

    def internal_link_project(connection, url):
        if not url.startswith(base + "/"):
            return None
        parts = urlsplit(url)
        path = parts.path.removeprefix(urlsplit(base).path)
        if match := re.fullmatch(r"/(?:tickets|knowledge)/([^/]+)", path):
            reference = match[1]
        elif path.rstrip("/") == "/knowledge" or parts.fragment.startswith("knowledge?"):
            query_string = parts.fragment.removeprefix("knowledge?") if parts.fragment.startswith("knowledge?") else parts.query
            reference = parse_qs(query_string).get("entry", [None])[0]
            if reference is None:
                return None
        elif match := re.fullmatch(r"task-(.+)", parts.fragment):
            reference = match[1]
        elif match := re.fullmatch(r"(?:event-)?([1-9][0-9]{0,18})(?:-log)?", (
            path.removeprefix("/activity/events/") if path.startswith("/activity/events/") else parts.fragment
        )):
            event_id = int(match[1])
            if event_id > projects.MAX_ID:
                return None
            event = connection.execute("SELECT task_id FROM events WHERE id = ?", (event_id,)).fetchone()
            return require_visible_task(connection, event["task_id"]) if event is not None else None
        else:
            return None
        return reference_project(connection, reference)

    def visible_record_links(connection, links, *, public_reader=False):
        visible = []
        for link in links:
            if url := link["url"]:
                key = knowledge_relationships.source_key(url, base)
                try:
                    if isinstance(key, str):
                        reference_project(connection, key)
                    elif isinstance(key, int):
                        scope, args = knowledge_records.stage_activity_scope(
                            connection, None if public_reader else actor_key(),
                        )
                        source = connection.execute(
                            f"SELECT task_id FROM events WHERE id = ? AND {scope}", (key, *args),
                        ).fetchone()
                        if source is None:
                            continue
                        require_visible_task(connection, source["task_id"])
                    else:
                        internal_link_project(connection, url)
                except (NotFound, RequestError):
                    continue
            visible.append(link)
        return visible

    def scope_record_activity(connection, item, *, public_reader):
        item["links"] = visible_record_links(connection, item.get("links", ()), public_reader=public_reader)
        audit = item.get("context", {}).get("audit", {})
        if audit.get("action") in ("reference-add", "reference-relabel", "reference-icon") and audit.get("label"):
            # Legacy audit events retained the label, but not its destination.
            matching = [{"url": source.url} for source in watches.explicit_source_links(connection, item["task_id"])
                        if source.label == audit["label"]]
            if matching and len(visible_record_links(connection, matching, public_reader=public_reader)) != len(matching):
                audit.pop("label")
        return item

    if personal_api_enabled:
        def personal_api_response(result, status=200):
            response = jsonify(result)
            response.status_code = status
            response.headers["Cache-Control"] = "no-store"
            return response

        def require_personal_api_origin():
            if request.headers.get("Origin") != origin:
                raise RequestError("Send setup requests from the board origin.", 403)

        def personal_api_browser(*, write=False):
            if write:
                require_personal_api_origin()
            return current_actor("human", write=write, sync_profile=False)["ledger_key"]

        @app.get("/api/v1/personal-agents/access")
        def personal_agent_access():
            return personal_api_response({"mode": "tailnet" if personal_agent_tailnet() else "login_required"})

        @app.route("/api/v1/personal-agents/publishing-instructions", methods=["GET", "PUT"])
        def personal_agent_instructions():
            if request.method != "PUT":
                owner = current_actor("human", sync_profile=False)["ledger_key"]
                return personal_api_response({"instructions": personal_agents.publishing_instructions(db(), owner)})

            owner = personal_api_browser(write=True)
            instructions = json_body({"instructions"}).get("instructions")
            if (not isinstance(instructions, str) or len(instructions) > personal_agents.MAX_INSTRUCTIONS
                    or re.search(r"[\x00\ud800-\udfff]", instructions)):
                raise RequestError(f"Provide instructions as text of at most {personal_agents.MAX_INSTRUCTIONS} characters.")
            with tasks_storage.write(db()) as connection:
                personal_agents.save_publishing_instructions(connection, owner, instructions)
            return personal_api_response({"instructions": instructions})

        def local_dri_question_mode(mode):
            if mode not in local_dri.QUESTION_MODES:
                raise RequestError("Choose local_prompt or taskboard for human questions.")
            return mode

        def local_dri_creation_fields(data):
            mode = local_dri_question_mode(data.get("human_questions", local_dri.LOCAL_PROMPT))
            name = text(data, "name", maximum=80)
            if len(name.splitlines()) != 1:
                raise RequestError("Use a one-line Local DRI name.")
            return name, mode

        def require_local_dri_project(connection, project):
            require_visible_project(connection, project)
            if ring1.private(connection, project):
                raise RequestError("Use a verified human or Team DRI for Ring 1 projects.", 403)

        def save_local_dri(connection, owner, project, name, mode):
            identifier = local_dri.register(connection, owner, raft_config["server_id"], project, name, mode)
            if ring1.dri_removed(connection, project, identifier):
                raise RequestError("That Local DRI was removed from the project. Choose a different name.", 409)
            return next(profile for profile in local_dri.owned(connection, owner, project=project)
                        if profile["id"] == identifier)

        def usable_local_dris(connection, owner, *, project=None):
            return [profile for profile in local_dri.owned(connection, owner, project=project)
                    if not ring1.dri_removed(connection, profile["project"], profile["id"])]

        @app.route("/api/v1/personal-agents/local-dris", methods=["GET", "POST"])
        def personal_local_dris():
            write = request.method == "POST"
            owner = personal_api_browser(write=write)
            if not write:
                return personal_api_response({"local_dris": usable_local_dris(db(), owner)})
            data = json_body({"project", "name", "human_questions"})
            name, mode = local_dri_creation_fields(data)
            project = project_filter(data)
            if project is None:
                raise RequestError("Choose one project for the Local DRI.")
            with tasks_storage.write(db()) as connection:
                require_local_dri_project(connection, project)
                saved = save_local_dri(connection, owner, project, name, mode)
            return personal_api_response({"local_dri": saved})

        @app.route("/api/v1/projects/<project>/local-dris", methods=["GET", "POST"])
        def project_local_dris(project):
            write = request.method == "POST"
            owner = personal_api_browser(write=write)
            if g.get("personal_agent_api") is not None:
                raise RequestError("Use the signed-in browser for setup.", 403)
            project = project_filter({"project": project})
            transaction = tasks_storage.write if write else tasks_storage.read
            with transaction(db()) as connection:
                require_visible_project(connection, project)
                if not can_manage_project_owners(connection, g.actor, project):
                    raise RequestError("Use a signed-in project owner or the board permission manager.", 403)
                require_local_dri_project(connection, project)
                if not write:
                    return personal_api_response({"local_dris": usable_local_dris(connection, owner, project=project)})
                name, mode = local_dri_creation_fields(json_body({"name", "human_questions"}))
                before = connection.total_changes
                saved = save_local_dri(connection, owner, project, name, mode)
                if connection.total_changes != before:
                    audit.record(connection, scope="private", actor=owner, operation="register-local-dri",
                                 record_type="local-dri", record_id=saved["id"], at=ledger.timestamp())
                    ledger.bump_revision(connection, project)
            return personal_api_response({"local_dri": saved})

        @app.put("/api/v1/personal-agents/local-dris/<identifier>")
        def personal_local_dri_question_settings(identifier):
            owner = personal_api_browser(write=True)
            mode = local_dri_question_mode(json_body({"human_questions"}).get("human_questions"))
            with tasks_storage.write(db()) as connection:
                profile = local_dri.registration(connection, identifier)
                if profile is None or ring1.dri_removed(connection, profile["project"], identifier):
                    raise NotFound()
                if not local_dri.set_human_questions(connection, identifier, owner, mode):
                    raise NotFound()
                saved = next(row for row in local_dri.owned(connection, owner, project=profile["project"])
                             if row["id"] == identifier)
            return personal_api_response({"local_dri": saved})

        @app.post("/api/v1/raft/local-dri-watcher")
        def personal_local_watcher():
            require_personal_api_origin()
            current_actor("agent", write=True, sync_profile=False)
            profile = g.get("local_dri")
            if profile is None:
                raise RequestError("Select an owned Local DRI to report watcher readiness.", 403)
            data = json_body({"watcher", "state", "requester"})
            try:
                watcher = str(UUID(text(data, "watcher", maximum=36)))
            except ValueError as error:
                raise RequestError("Use the watcher's stable run UUID.") from error
            state = data.get("state")
            if state not in ("active", "stopped"):
                raise RequestError("Choose active or stopped as the watcher state.")
            requester = require_person(text(data, "requester", maximum=160), "agent") if state == "active" else None
            if requester == profile["actor"]:
                raise RequestError("Choose a different agent as the Local DRI's requester.")
            with tasks_storage.write(db()) as connection:
                local_dri.mark_watcher(connection, profile["actor"], watcher, requester)
                ready = local_dri.ready(connection, profile["actor"], profile["project"])
            return personal_api_response({"project": profile["project"], "watcher_ready": ready,
                                          "receipt": "Local DRI watcher state recorded."})

        @app.post("/api/v1/personal-agents/cli-authorize")
        def personal_agent_cli_authorize():
            owner = personal_api_browser(write=True)
            challenge = json_body({"challenge"}).get("challenge")
            if not isinstance(challenge, str) or not personal_agents.CLI_CHALLENGE.fullmatch(challenge):
                raise RequestError("Open the sign-in link printed by the Taskboard CLI.")
            binding = raft.browser_session_binding()
            if binding is None:
                raise RequestError("Sign in again to approve the Taskboard CLI.", 401)
            with tasks_storage.write(db()) as connection:
                if not personal_agents.authorize_cli(connection, challenge, owner, binding[0]):
                    raise RequestError("This sign-in request already has an approval.", 409)
            return personal_api_response({"authorized": True})

        @app.post("/api/v1/personal-agents/cli-exchange")
        def personal_agent_cli_exchange():
            require_personal_api_origin()
            verifier = json_body({"verifier"}).get("verifier")
            if not isinstance(verifier, str) or not personal_agents.CLI_VERIFIER.fullmatch(verifier):
                raise RequestError("Use the Taskboard CLI to complete sign-in.")
            challenge = sha256(verifier.encode()).hexdigest()
            approval = personal_agents.cli_approval(db(), challenge)
            if approval is None:
                return personal_api_response({"authorized": False}, 202)
            digest = approval["browser_session"]
            identity = raft.identity_for_session(digest)
            if identity is None and raft.identity_temporarily_unavailable():
                raise RequestError("Raft sign-in verification is temporarily unavailable.", 503)
            remaining = raft.human_session_remaining(digest)
            actor = profiles.for_identity(db(), identity) if identity and identity.kind == "human" else None
            if actor is None or actor["ledger_key"] != approval["owner"] or remaining is None:
                raise RequestError("Sign in again to complete the Taskboard CLI login.", 401)
            with tasks_storage.write(db()) as connection:
                if not personal_agents.consume_cli_approval(connection, challenge, approval["owner"], digest):
                    return personal_api_response({"authorized": False}, 202)
                result = personal_agents.issue(connection, approval["owner"], digest, remaining, "Taskboard CLI")
            return personal_api_response(result)

        @app.post("/api/v1/personal-agents/cli-logout")
        def personal_agent_cli_logout():
            require_personal_api_origin()
            scheme, _, token = request.headers.get("Authorization", "").partition(" ")
            if scheme.lower() != "bearer" or not personal_agents.API_TOKEN.fullmatch(token):
                raise RequestError("Use the Taskboard CLI to sign out.", 401)
            with tasks_storage.write(db()) as connection:
                personal_agents.revoke_token(connection, token)
            return "", 204

        @app.route("/api/v1/personal-agents/connections", methods=["GET", "POST"])
        def personal_agent_connections():
            write = request.method == "POST"
            owner = personal_api_browser(write=write)
            if write:
                data = json_body({"session"})
                label = text(data, "session", maximum=80)
                if len(label.splitlines()) != 1:
                    raise RequestError("Provide a one-line session name.")
                binding = raft.browser_session_binding()
                if binding is None:
                    raise RequestError("Sign in again before creating a connection.", 401)
                with tasks_storage.write(db()) as connection:
                    result = personal_agents.issue(connection, owner, *binding, label)
            else:
                result = {"connections": [dict(row) for row in personal_agents.list_connections(db(), owner)]}
            return personal_api_response(result)

        @app.delete("/api/v1/personal-agents/connections/<uuid:identifier>")
        def personal_agent_connection_delete(identifier):
            owner = personal_api_browser(write=True)
            with tasks_storage.write(db()) as connection:
                if not personal_agents.revoke(connection, owner, str(identifier)):
                    raise NotFound()
            return "", 204

    if personal_codex_pilot:
        pilot = personal_codex_pilot
        connect_path = f"{prefix}/personal-codex"

        def pilot_reporting_auth():
            # This header is set by trusted ingress. The outer portal middleware
            # authenticates the forwarding portal before this route runs.
            if (pilot.reporting_auth == personal_codex.TAILNET
                    and request.headers.get("X-Portal-Auth-Method") == "tailscale"):
                return personal_codex.TAILNET
            return personal_codex.LOGIN_REQUIRED

        def pilot_human(*, write=False):
            if write and request.headers.get("Origin") != origin:
                raise RequestError("Open the connection page on the board to make changes.", 403)
            actor = current_actor("human", write=write, sync_profile=False)
            if actor["subject"] != pilot.subject:
                raise NotFound()
            return actor["ledger_key"]

        def pilot_page(owner, number, **fields):
            sessions = personal_codex.list_connections(db(), owner, number)
            response = app.make_response(render_template_string(
                personal_codex.CONNECT_PAGE, connect_path=connect_path, ticket=pilot.ticket,
                sessions=sessions, reporting_auth=pilot_reporting_auth(), branding=branding, prefix=prefix, **fields,
            ))
            response.headers["Cache-Control"] = "no-store"
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                "frame-ancestors 'none'; base-uri 'none'"
                + ("; img-src 'self'" if branding.icon else "")
            )
            return response

        def issue_pilot_connection(owner, number, data):
            label = text(data, "session", maximum=80)
            if len(label.splitlines()) != 1:
                raise RequestError("Provide a one-line session name.")
            try:
                with tasks_storage.write(db()) as connection:
                    return personal_codex.issue(connection, number, owner, label)
            except ValueError as error:
                raise RequestError(str(error), 409) from error

        def revoke_pilot_connection(owner, grant):
            with tasks_storage.write(db()) as connection:
                if not personal_codex.revoke(connection, owner, task_number(pilot.ticket), grant):
                    raise NotFound()

        def pilot_json(**data):
            response = jsonify(data)
            response.headers["Cache-Control"] = "no-store"
            return response

        @app.get("/api/v1/personal-codex/status")
        def personal_codex_status():
            owner = pilot_human()
            connections = personal_codex.list_connections(db(), owner, task_number(pilot.ticket))
            return pilot_json(ticket=pilot.ticket, reporting_auth=pilot_reporting_auth(),
                              connections=[dict(row) for row in connections])

        @app.post("/api/v1/personal-codex/connections")
        def personal_codex_create_connection():
            owner = pilot_human(write=True)
            data = json_body({"session"})
            token = issue_pilot_connection(owner, task_number(pilot.ticket), data)
            return pilot_json(token=token)

        @app.delete("/api/v1/personal-codex/connections/<uuid:grant>")
        def personal_codex_delete_connection(grant):
            revoke_pilot_connection(pilot_human(write=True), str(grant))
            return "", 204

        @app.route("/personal-codex", methods=["GET", "POST"])
        def personal_codex_connect():
            if request.method == "GET":
                try:
                    pilot_human()
                except RequestError as error:
                    if error.status != 401:
                        raise
                    return redirect(f"{prefix}/auth/login?fragment=%23personal-codex")
                return redirect(f"{prefix}/#personal-codex")
            owner = pilot_human(write=True)
            number = task_number(pilot.ticket)
            token = issue_pilot_connection(owner, number, request.form)
            return pilot_page(owner, number, token=token)

        @app.post("/personal-codex/revoke")
        def personal_codex_revoke():
            owner = pilot_human(write=True)
            grant = text(request.form, "connection", maximum=36)
            revoke_pilot_connection(owner, grant)
            return redirect(connect_path, code=303)

        def pilot_access(connection, ticket):
            if ticket != pilot.ticket:
                raise NotFound()
            authorization = request.headers.get("Authorization", "")
            if not authorization and pilot_reporting_auth() == personal_codex.TAILNET:
                if request.method == "POST" and request.headers.get("Origin") != origin:
                    raise RequestError("Send progress from the Taskboard origin.", 403)
                try:
                    task, owner = personal_codex.tailnet_ticket(
                        connection, task_number(ticket), raft_config["server_id"], pilot.subject,
                    )
                except ValueError as error:
                    raise RequestError(str(error), 409) from error
                return {"owner": owner}, task, True
            try:
                reporter, task = personal_codex.authorized_connection(connection, pilot, ticket, authorization)
                return reporter, task, False
            except PermissionError as error:
                raise RequestError(str(error), 401) from error

        @app.get("/api/v1/personal-codex/tickets/<ticket>")
        def personal_codex_ticket(ticket):
            def render(projection):
                with tasks_storage.read(db()) as connection:
                    _, task, _ = pilot_access(connection, ticket)
                    if projection is not None:
                        task = projection.task(task)
                    return pilot_json(ticket=ticket, title=task["title"], status=task["display_state"],
                                      brief=task["brief"], next_step=task["note"])

            return compatible_answer_read(render)

        @app.post("/api/v1/personal-codex/tickets/<ticket>/progress")
        def personal_codex_progress(ticket):
            with tasks_storage.write(db()) as connection:
                reporter, task, tailnet = pilot_access(connection, ticket)
                fields = {"replay_key", "headline", "details"}
                if tailnet:
                    fields.update({"session_id", "session"})
                data = json_body(fields)
                if tailnet:
                    session = text(data, "session", maximum=80)
                    if len(session.splitlines()) != 1:
                        raise RequestError("Provide a one-line session name.")
                    try:
                        session_id = str(UUID(text(data, "session_id", maximum=36)))
                    except ValueError as error:
                        raise RequestError("Provide a UUID as session_id.") from error
                    reporter.update(id=session_id, label=session)
                key = text(data, "replay_key", maximum=128)
                if not personal_codex.REPLAY_KEY.fullmatch(key):
                    raise RequestError("Use an ASCII replay key of up to 128 characters.")
                headline = text(data, "headline")
                details = activity_details(headline, data.get("details", ""))
                try:
                    event = personal_codex.append_progress(
                        connection, reporter, task, key, headline, details, tailnet=tailnet,
                    )
                except ValueError as error:
                    raise RequestError(str(error), 409) from error
            return {"ticket": ticket, "event_id": event}

    def decision_request_id(task, actor):
        if (actor is not None and actor["kind"] == "human" and task["waiting_on"] == actor["ledger_key"]
                and task["state"] in ledger.TRANSITIONS["decide"][0]):
            return task["event_id"]
        return None

    def decision_reminder_day(request_id):
        reminder = db().execute("SELECT remind_on FROM decision_reminders WHERE request_event_id = ?",
                                (request_id,)).fetchone()
        return reminder["remind_on"] if reminder else None

    def pending_peer_review(connection, task_id, ask):
        return bool(ask["review_run_id"] or peer_asks.pending_manual_review(connection, task_id)
                    or peer_asks.pending_stamp_review(connection, task_id))

    def compatible_answer_reads():
        return not (local_readonly or marketplace)

    def answer_responder_key():
        # A Personal Agents connection can act with the same key as its human owner.
        return actor_key() if g.get("personal_agent_api") is None else None

    def can_resolve_ticket_request(actor):
        return (actor is not None and actor["kind"] in {"human", "agent"} and actor_key() is not None
                and not g.get("personal_agent_api") and not g.get("external_agent"))

    def team_ask_project_open(connection, actor, project):
        return (not ring1.dri_removed(connection, project, actor["ledger_key"])
                and projects.archived_at(connection, project) is None)

    def can_answer_team_ask(connection, actor, project):
        return can_resolve_ticket_request(actor) and team_ask_project_open(connection, actor, project)

    def can_author_team_ask(connection, actor, project):
        approved_human_cli = actor["kind"] == "human" and g.get("personal_agent_api") == "login_required"
        return (can_resolve_ticket_request(actor) or approved_human_cli) and team_ask_project_open(connection, actor, project)

    def answer_editing_enabled():
        fixture_replay = app.testing and app.extensions.get("decision_answer_replay") is True
        return compatible_answer_reads() and (decision_answer_edits or fixture_replay)

    def compatible_answer_read(render, *, signed=False):
        if request.method != "GET" or not compatible_answer_reads():
            return render(None)
        if signed:
            current_actor(required=True)
        for _ in range(3):
            projection = decision_edits.AnswerProjection(db())
            result = render(projection)
            if decision_edits.authorize_disclosure(db(), projection.generations, viewer=answer_responder_key(),
                                                   at=ledger.timestamp()):
                return result
        raise RequestError("The decision answer changed during this read. Try again.", 503)

    def feedback_detail(connection, task, actor):
        import tasks_feedback

        allowed = (actor is not None and actor_key() is not None and bool(task["dri"])
                   and not local_readonly and not marketplace
                   and projects.archived_at(connection, projects.row_project(task)) is None
                   and not knowledge_records.is_archived(connection, task["id"]))
        return tasks_feedback.detail(connection, task, base, can_submit=allowed)

    def feedback_action(actor, number, data, *, configure=False):
        import tasks_feedback

        if not actor_key() or marketplace:
            raise RequestError("Use a signed board identity for feedback.", 403)
        with tasks_storage.write(db()) as connection:
            project = require_visible_task(connection, number)
            task = ledger.find_task(connection, number)
            if task is None or ledger.is_knowledge(task):
                raise NotFound()
            require_editable_archive_state(connection, number, project=project)
            if not task["dri"]:
                raise RequestError("Assign an owner before collecting feedback.", 409)
            key = actor["ledger_key"]
            if configure:
                if key != task["dri"]:
                    raise RequestError("Only the record owner can configure feedback.", 403)
                enabled = data.get("enabled")
                if type(enabled) is not bool:
                    raise RequestError("Set enabled to true or false.")
                question = text(data, "question", optional=True, maximum=500)
                if question is not None and not enabled:
                    raise RequestError("Enable feedback to set a question.")
                options = question_options(data)
                if options:
                    if not enabled:
                        raise RequestError("Enable feedback to set options.")
                    require_question_choices(options)
                return tasks_feedback.configure(connection, task, key, enabled, question, options)
            choice = text(data, "choice", maximum=120, optional=True)
            other = data.get("other", False)
            if type(other) is not bool or (other and choice):
                raise RequestError("Choose one listed option or Other.")
            answer = text(data, "answer", maximum=4000, optional=bool(choice)) or choice
            request_key = ask_request_key(data)
            if request_key is None:
                raise RequestError("Provide a stable request key for feedback.")
            try:
                return tasks_feedback.submit(connection, task, key, answer, request_key, base,
                                             human=actor["kind"] == "human", choice=choice, other=other)
            except ValueError as error:
                raise RequestError(str(error), 409) from error

    def detail(number, actor, *, answer_projection=None):
        key = actor["ledger_key"] if actor is not None else None
        project = require_visible_task(db(), number)
        try:
            stored = ledger.get_task(db(), number)
            archived = knowledge_records.is_archived(db(), number)
            details_editable = not archived and can_edit_shared_content(db(), actor, stored, project)
            result = query().detail(number, project_extensions=project_extensions, owner=key,
                                    answer_projection=answer_projection, worker_viewer=actor_key(),
                                    link_editor=details_editable and not local_readonly)
        except ValueError as error:
            raise RequestError(str(error), 404) from error
        task = result["task"]
        done_locked = ledger.work_ticket_locked(task)
        request_id = decision_request_id(task, actor)
        task["decision_request_id"] = request_id
        if request_id is not None:
            edits = capacity.correct_prompts(db(), "decision", [task], "event_id", "note")
        if request_id is not None and (day := decision_reminder_day(request_id)) is not None:
            task["remind_on"] = day
        if key is not None:
            result["watching"] = watches.watches_task(db(), key, number)
        if not marketplace and task["key"] == release_queue_ticket:
            result["active_release"] = releases.active_release(db())
        project, _ = projects.identifier(task["key"])
        allowed = key is not None and projects.manages(db(), project, key)
        is_note = ledger.is_knowledge(task)
        if (not is_note and actor and actor["kind"] == "agent" and task["state"] == "in_progress"
                and workflow_settings.effective(db(), project)["wait_evidence_required"]):
            task["wait_prompt"] = agent_guidance.project_prompt(db(), project, tasks_guidance.WAIT)["prompt"]
        if (not is_note and raft_config and not local_readonly and not marketplace and actor
                and actor["kind"] == "agent" and key == stored["dri"] and task["state"] == "in_progress"
                and not g.get("personal_agent_api") and not g.get("local_dri") and not g.get("external_agent")):
            pause = db().execute(
                """SELECT until_at, reason FROM cue_pauses
                   WHERE task_id = ? AND owner = ? AND kind = 'stalled' AND until_at > ?""",
                (number, key, ledger.timestamp()),
            ).fetchone()
            result["stalled_pause"] = {"until": pause["until_at"], "reason": pause["reason"]} if pause else None
        if not is_note and not local_readonly and not marketplace:
            result["feedback"] = feedback_detail(db(), stored, actor)
            if actor_key() and actor_key() == stored["dri"]:
                if suggestions := tasks_fyi.owner_suggestions(db(), number, actor_key()):
                    people = profiles.visible_by_keys(db(), [item["author"] for item in suggestions], base)
                    for item in suggestions:
                        item["author_profile"] = people.get(item["author"])
                    result["fyi_suggestions"] = suggestions
        ticket_requests = can_resolve_ticket_request(actor)
        team_can_resolve = not is_note and ticket_requests and can_answer_team_ask(db(), actor, project)
        if not is_note and (key is not None or portal_reader) and not local_readonly:
            if asks := query().ticket_asks(number, key, include_person=ticket_requests, team_can_resolve=team_can_resolve):
                result["ticket_asks"] = asks
        if not is_note and ticket_requests:
            if task["state"] == "human_review" and task["waiting_on"]:
                recipient = task["waiting_on"]
                result["ticket_question"] = {
                    "request_id": task["event_id"], "recipient": recipient,
                    "recipient_profile": profiles.visible_by_keys(db(), [recipient], base).get(recipient),
                    "assigned_to_viewer": recipient == key,
                }
                if request_id is not None and not task["context"].get("human_wait"):
                    config = capacity.policy(db())
                    question = result["ticket_question"]
                    question.update(capacity.ticket_schedule(task["context"], task["priority"],
                                                             edits.get(request_id, {}), config))
                    question.update(capacity.urgency(db(), project, question["priority"], labels=config["labels"]))
                if task["context"].get("selection_mode") == "multiple":
                    result["ticket_question"]["selection_mode"] = "multiple"
        goal = None
        if (key is not None or portal_reader) and not local_readonly and not is_note:
            if linked_goals := goal_outcomes.linked_goals(db(), number, actor_key()):
                result["linked_goals"] = linked_goals
            if (goal := goal_outcomes.read_for_ticket(db(), number, key)) is not None:
                result["goal_ticket"] = task["key"]
                if key is not None:
                    today = goal_outcomes.outcome_timestamp().astimezone(goals.PACIFIC).date().isoformat()
                    result["goal_health"] = goal_list_evidence.goal_health(db(), goal, key, today)
        if (actor_key() is not None or portal_reader) and not local_readonly:
            selected = relationship_goal(db(), actor, goal, task=stored) if goal else relationship_ticket(
                db(), actor, stored, project,
            )
            result.update(relationship_detail(db(), actor, selected))
            if request.args.get("knowledge_support") == "true" and knowledge_records.is_maintained(db(), stored):
                external = g.get("external_agent")
                support = result
                if actor is None:
                    sources = query().links(
                        [(source.label, source.url) for source in watches.explicit_source_links(db(), number)],
                        allow_slack=True,
                    )
                    support = {**result, "related_tasks": [], "sources": visible_record_links(
                        db(), sources, public_reader=True,
                    )}
                result["knowledge_support"] = knowledge_relationships.supporting_details(
                    db(), number, support, base, actor_key(), project=external["project"] if external else None,
                )
        editable = allowed or (not is_note and key is not None and task["dri"] == key)
        owns = key is not None and key == task["dri"]
        if owns and task["state"] == "waiting":
            linked = linked_request_for_question(db(), number, task["event_id"], key)
            if (linked and linked["handled_at"] is None and linked["canceled_at"] is None
                    and linked["ready_event_id"] is None):
                recipient = linked["recipient"]
                person = profiles.get(db(), recipient)
                if (person and person["kind"] == "human" and person["server_id"] == actor["server_id"]
                        and ring1.visible(db(), project, recipient)):
                    result["attention_replacement"] = {
                        "request_id": linked["id"], "wait_event": task["event_id"], "recipient": recipient,
                        "recipient_name": person["name"] or person["username"] or recipient, "reason": linked["reason"],
                    }
        if result["goal"] and not local_readonly:
            result["routine_explore_paused"] = goals.exploration_pauses(
                db(), task["dri"], ledger.timestamp(),
            )(project, number)
        if owns and result["goal"] and task["state"] not in ("done", "closed"):
            result["goal_review_prompt"] = agent_guidance.project_prompt(db(), project, tasks_guidance.GOAL_REVIEW)
            with nullcontext(db()) if db().in_transaction else tasks_storage.read(db()) as connection:
                result["goal_occurrences"] = presented_goal_occurrences(connection, key, project, ticket=task["key"])
        if key is not None and task["state"] in ("ready", "in_progress"):
            run = next((run for run in result["workers"]
                        if run["status"] in ("planned", "running", "reported")
                        and (key == run["worker"] or owns and run["status"] == "reported")), None)
            ask = task.get("peer_request")
            if owns and ask and ask["phase"] in ("asked", "in_progress") and pending_peer_review(db(), number, ask):
                result["workflow_prompt"] = agent_guidance.workflow_prompt(db(), project, tasks_guidance.REVIEW_HANDOFF)
            elif run:
                name = (tasks_guidance.REVIEW_HANDOFF if run["role"] == "review" and key == run["worker"]
                        else tasks_guidance.WORKER_HANDOFF)
                result["workflow_prompt"] = agent_guidance.workflow_prompt(db(), project, name)
            elif (owns and actor["kind"] == "agent" and not (is_note or result["goal"])
                  and (not ask or ask["phase"] in ("asked", "in_progress"))):
                if task["state"] == "ready":
                    name = tasks_guidance.READY_PICKUP
                else:
                    name = tasks_guidance.NEXT_ACTION if ask else tasks_guidance.STALLED_FOLLOW_UP
                prompt = agent_guidance.workflow_prompt(db(), project, name)
                if prompt["prompt"]:
                    result["workflow_prompt"] = prompt
        if archived:
            task["archived"] = True
            editable = False
        if key is not None and not is_note and (fields := ticket_fields.definitions(db(), project)):
            configured = ticket_fields.detail(db(), number, project, fields, result["workers"], editable=details_editable)
            for field in configured["fields"]:
                if "links" in field:
                    field["links"] = query().links(field["links"], event_id=field["event_id"])
            result["ticket_fields"] = configured
        ordinary = not (is_note or result["goal"] or task.get("peer_request"))
        if key is not None and ordinary:
            rollout = rollouts.get(db(), number)
            rollout_editable = task["state"] not in ("done", "closed") and (
                details_editable or (rollout is not None and rollout["owner"] == key)
            )
            if rollout or rollout_editable:
                owner = profiles.get(db(), rollout["owner"]) if rollout else None
                result["rollout"] = {
                    "current": rollout, "editable": rollout_editable,
                    "owner_name": (owner["name"] or owner["username"]) if owner else None,
                }
        collaborator = ordinary and not archived and can_collaborate_on_transition(db(), actor, task)
        may_close = (editable or collaborator) and not is_note
        if ask := task.get("peer_request"):
            may_close = key is not None and (key == ask["requester"] or allowed)
        labels = ledger.task_tags(db(), task["id"])
        if labels:
            task["tags"] = labels
        if (key is not None or portal_reader) and (staged := knowledge_records.links(
            db(), number, principal=actor_key(), include_source=True,
        )):
            result["knowledge_stages"] = staged
        recurrence_definition = ledger.ticket_recurrence_definition(db(), number)
        live_recurrence = recurrence_definition is not None and recurrence_definition["state"] != "canceled"
        if allowed and not done_locked and not task.get("queued_for_release") and movable_ticket(
            task["key"], knowledge=is_note or (task["state"] == "done" and knowledge_records.DECISION_TAG in labels),
            goal=result["goal"], peer_request=task.get("peer_request"),
        ):
            if destinations := move_destinations(db(), task, key, project):
                if live_recurrence:
                    result["move_block_reason"] = "Cancel recurrence before moving this ticket to another project."
                else:
                    result["move_destinations"] = destinations
        ownership = []
        if ordinary and not archived:
            if allowed:
                ownership = ledger.ownership_actions(task)
            elif (project_writer_in_scope(actor, project) and not linked_peer_wait(db(), stored)
                  and "reassign" in ledger.ownership_actions(task)):
                ownership = ["reassign"]
        if live_recurrence and ownership:
            ownership = [action for action in ownership if action == "reopen"]
            result["ownership_block_reason"] = ledger.recurring_ownership_block_reason(db(), recurrence_definition)
        if collaborator and task["state"] == "done":
            ownership = ["reopen"]
        advisory = ledger.reassign_advisory(task, key) if "reassign" in ownership else None
        recurring_park = ledger.parked_for_recurrence(db(), task, project)
        started_review = (live_recurrence and task["state"] in ("ready", "in_progress")
                          and ledger.has_started_ticket_review(db(), stored))
        block_review_start = started_review and not ledger.can_resume_started_review(stored)
        transition_actions = [
            step for step in ledger.PROJECT_WRITER_TRANSITIONS
            if step not in ("park", "remind") and (step != "done" or not live_recurrence)
            and (step != "start" or not block_review_start)
            and task["state"] in ledger.TRANSITIONS[step][0]
        ] if not recurring_park and ordinary and task["dri"] and (owns or collaborator) else []
        if recurring_park and ordinary and owns and not archived:
            transition_actions = ["update"]
        if allowed and ordinary and not task["dri"] and not recurring_park:
            if backlog_step := ledger.UNASSIGNED_BACKLOG_TRANSITIONS.get(task["state"]):
                transition_actions = [backlog_step]
        needs_you_actions = []
        if owns and not is_note and not archived and not done_locked:
            needs_you_actions.append("attention")
            if task["state"] in ledger.TRANSITIONS["assign-human"][0]:
                needs_you_actions.append("decision")
        return {
            **result, "ownership_actions": ownership,
            **({"reassign_advisory": advisory} if advisory else {}),
            "can_assign_on_reopen": allowed and not live_recurrence and not archived,
            **({"can_ask_agent": True} if owns and not is_note and not archived and not done_locked else {}),
            "transition_actions": transition_actions,
            **({"needs_you_actions": needs_you_actions} if needs_you_actions else {}),
            "tag_editable": details_editable,
            **({"done_locked": True} if done_locked else {}),
            "can_tag_decision_record": not is_note and editable and not done_locked,
            "can_edit_checklist": not is_note and editable and not done_locked,
            "can_edit_checklist_text": not is_note and details_editable,
            "can_close": not live_recurrence and not is_note and may_close and task["state"] != "done",
            "can_edit_details": details_editable,
            "can_add_reference": details_editable and not local_readonly,
            **({"can_log_activity": not archived and can_write_knowledge(db(), actor, project)} if is_note else {}),
            "can_stage_knowledge": not local_readonly and not is_note and editable,
            "can_edit_parking": (
                not recurring_park and not is_note and bool(task["dri"])
                and (owns or collaborator) and not result["goal"]
                and task["state"] in ledger.TRANSITIONS["park"][0]
                and not started_review
            ),
            "can_confirm_blocker": not is_note and (editable or collaborator)
            and has_verifiable_blocker(task["state"], task["context"]),
        }

    def has_verifiable_blocker(state, context):
        return state == "waiting" and not context.get("peer_ask_ticket") and (
            "blocked_by" in context or context.get("wait_kind") in ("automation", "external")
        )

    def confirm_blocker(actor, number, wait_event, note, links, force_reason=None, *, blocker_event=None):
        key = actor["ledger_key"]
        with tasks_storage.write(db()) as connection:
            task = ledger.get_task(connection, number)
            project = projects.row_project(task)
            require_visible_project(connection, project)
            for _, url in links:
                require_same_ring(connection, project, internal_link_project(connection, url))
            authorized = task["dri"] == key or projects.manages(connection, projects.row_project(task), key)
            if not authorized and not can_collaborate_on_transition(connection, actor, task):
                raise RequestError("Only the ticket owner or project manager can confirm its blocker.", 403)
            context = ledger.event_context(task)
            if not has_verifiable_blocker(task["state"], context) or task["event_id"] != wait_event:
                raise RequestError("This blocker has changed. Open the current ticket before confirming it.", 409)
            if blocker_id := context.get("blocked_by"):
                require_same_ring(connection, project, require_visible_task(connection, blocker_id))
                blocker = ledger.get_task(connection, blocker_id)
                step = context.get("blocked_by_step")
                if step:
                    completion = ledger.checklist_completion_event(connection, blocker_id, step)
                    if completion is None:
                        raise RequestError("The linked checklist step has no verified completion.", 409)
                elif blocker["state"] != "done":
                    raise RequestError("The linked ticket is neither Done nor Closed.", 409)
                if blocker_event is not None:
                    resolution = query(connection).linked_wait_resolution(number, project, wait_event)
                    if not resolution or blocker_event != resolution["blocker_event"]:
                        raise RequestError("The linked completion changed. Recheck signed Inbox before confirming it.", 409)
                target = projects.row_reference(blocker)
                anchor = blocker_id if projects.row_project(blocker) == projects.DEFAULT else target
                source = completion if step else blocker_event
                reference = f"event-{source}-log" if source is not None else f"task-{anchor}"
                label = "Closed blocker" if not step and blocker["display_state"] == "closed" else "Completed blocker"
                links = [(label, f"{base}/#{reference}"), *links]
            else:
                if blocker_event is not None:
                    raise RequestError("Use a linked completion event only for a ticket blocker.")
                if not links:
                    raise RequestError("Include a link to the verified automation result.")
            override = {} if authorized or not task["dri"] else ledger.transition_override(
                task, "confirm-blocker", force_reason,
            )
            if context.get("blocked_by_step"):
                override["blocker_completion_event"] = completion
            event = ledger.record_confirmed_blocker(connection, task, key, note, links, override)
            ledger.bump_revision(connection, project)
        return {"receipt": f"{projects.row_reference(task)} · Blocker confirmed", "event_id": event}

    def worker_check(actor, data, *, write):
        run_id = record_id(data.get("run"), "W-", "run ID")
        key = actor["ledger_key"]
        mode = text(data, "mode", maximum=6) if write else None
        at = None
        if write:
            if mode not in ("at", "report", "clear") or (mode == "at") != ("at" in data):
                raise RequestError("Choose at with a timestamp, report, or clear.")
            if mode == "at":
                try:
                    at = ledger.defer_time(text(data, "at", maximum=40))["defer_until"]
                except ValueError as error:
                    raise RequestError(str(error)) from error
        transaction = tasks_storage.write if write else tasks_storage.read
        with transaction(db()) as connection:
            try:
                run = workers.get_run(connection, run_id)
                task = ledger.get_task(connection, run["task_id"])
            except ValueError as error:
                raise RequestError(str(error), 404) from error
            require_visible_project(connection, projects.row_project(task))
            if key not in (run["worker"], task["dri"]):
                raise RequestError("Only the worker or ticket owner can access this checkpoint.", 403)
            checkpoint = workers.wake_check(connection, run_id)
            if write:
                if key != task["dri"] and (mode == "report" or (checkpoint and checkpoint["mode"] == "report")):
                    raise RequestError("The ticket owner manages the report checkpoint.", 403)
                if mode != "clear" and (run["status"] not in ("running", "reported")
                                        or task["display_state"] not in ("ready", "in_progress")):
                    raise RequestError("Set a checkpoint on a launched run on active work.", 409)
                if mode != "clear" and connection.execute(
                    "SELECT 1 FROM peer_asks WHERE review_run_id = ?", (run_id,),
                ).fetchone():
                    raise RequestError("Follow the linked peer request for this review.", 409)
                if mode == "at" and run["status"] != "running":
                    raise RequestError("The run already reported. Use its result or set a report checkpoint.", 409)
                old_setting = (checkpoint["mode"], checkpoint["at"]) if checkpoint else ("clear", None)
                if old_setting != (mode, at):
                    note = {"at": f"Wake check scheduled for {at}", "report": "Wake when the worker reports",
                            "clear": "Wake check cleared"}[mode]
                    event = ledger.record(
                        connection, task["id"], "log", key, task["state"], f"W-{run_id} · {note}", None, [],
                        {"audit": {"action": "worker-check", "run_id": run_id, "mode": mode, "at": at}},
                    )
                    ledger.bump_revision(connection, projects.row_project(task))
                    checkpoint = None if mode == "clear" else {"id": event, "mode": mode, "at": at}
        result = {"run": f"W-{run_id}", "ticket": projects.row_reference(task), "checkpoint": checkpoint}
        if write:
            result["receipt"] = f"W-{run_id} · Worker wake checkpoint saved"
        return result

    def transition_force_reason(data):
        force = str(data.get("force", False)).lower()
        if force not in ("true", "false"):
            raise RequestError("force must be true or false.")
        if force == "false" and "force_reason" in data:
            raise RequestError("Use force=true when supplying a force reason.")
        if force == "true":
            value = data.get("force_reason")
            if not isinstance(value, str) or not value.strip():
                raise AdvisoryReasonRequired("force")
            return writing_text(data, "force_reason")
        return None

    def confirm_peer_content(connection, actor, task, action, data):
        if actor["kind"] != "agent":
            return {}
        key = actor["ledger_key"]
        project = projects.row_project(task)
        knowledge = knowledge_records.is_maintained(connection, task)
        if action != "edit-task-details" and (knowledge or task["dri"] != key):
            if not can_write_knowledge(connection, actor, project):
                raise PermissionError("You need project write access to add Activity to this record.")
        maintainer = None
        if knowledge:
            maintainer = knowledge_records.maintenance_assignments(connection, (task["id"],)).get(task["id"])
        owner = maintainer["id"] if maintainer else task["dri"]
        reason = transition_force_reason(data)
        if owner == key:
            return {}
        if reason is not None:
            return ledger.override_audit(action, reason, owner)
        if (not owner and action == "record-activity" and g.get("local_dri") and ledger.is_knowledge(task)
                and knowledge_records.creator(connection, task["id"]) == key):
            return {}
        reference = projects.row_reference(task)
        if owner:
            profile = maintainer or profiles.get(connection, owner)
            name = (profile["name"] if profile is not None else None) or owner
            relationship = "maintained" if knowledge else "owned"
            message = f"{reference} is {relationship} by {name}. Ask them to make the change or take responsibility if eligible."
        elif knowledge:
            message = f"{reference} has no assigned Knowledge maintainer. Ask a project manager to assign maintenance."
        else:
            message = f"{reference} is unassigned. Take ownership through the existing assignment action if eligible."
        raise PeerContentConfirmationRequired(
            f"{message} To continue anyway, send force=true with a specific force_reason."
        )

    def native_signed_work(action, actor):
        return (request.endpoint == f"raft_action_{action}" and actor["kind"] == "agent"
                and not any(g.get(kind) for kind in ("local_dri", "personal_agent_api", "external_agent")))

    def ask_write_policy(connection, task, sender, recipient, now):
        project = projects.row_project(task)
        settings = workflow_settings.effective(connection, project)
        quota = ask_policy.recipient(connection, project, recipient, now, settings)
        _, ticket = query(connection).ask_summary(sender, task["id"], settings, now)
        policy = {"ticket": ticket, "recipient": quota}
        return policy

    def confirm_ask_text(connection, project, data, field):
        recommendation = workflow_settings.effective(connection, project)["writing_recommendation"]
        ledger.check_text_length(field, data[field], force_text=force_text(data), recommendation=recommendation)

    def check_pending_ask(connection, task, recipient, data, *, replacing_request=None, replacing_decision=None):
        reason = transition_force_reason(data)
        if reason is None and ask_policy.pending_on_ticket(
            connection, task, recipient,
            replacing_request=replacing_request, replacing_decision=replacing_decision,
        ):
            raise AskAlreadyPending()
        return reason

    def review_rationale(data):
        return {field: writing_text(data, field) for field in ledger.REVIEW_FIELDS if field in data}

    def prepare_decision_ask(command, actor, args, links, data):
        schedule = capacity.metadata(data)
        key = getattr(args, "decision_request_key", None)
        if key is None:
            identity = None
        else:
            payload = [command, args.on, args.note, args.option, args.selection_mode, links,
                       getattr(args, "details", None), getattr(args, "reason", None)]
            if getattr(args, "review_rationale", None):
                payload.append(args.review_rationale)
            if priority := getattr(args, ledger.ASK_PRIORITY_FIELD, None):
                payload.append(priority)
            if getattr(args, "request_tags", None):
                payload.append(args.request_tags)
            if schedule:
                payload.append(schedule)
            if "review_at" in data:
                payload.append({"review_at": data["review_at"]})
            identity = {"key": key, "digest": sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()}

        def retry(connection):
            if identity is None:
                return
            task = ledger.get_work_task(connection, args.id)
            if task["dri"] != args.by:
                raise RequestError("Only the ticket owner can retry a Decision send.", 403)
            saved = connection.execute(
                f"""SELECT id, context FROM events WHERE task_id = ? AND actor = ?
                     AND action IN ('assign-human', 'redirect-decision')
                     AND {tasks_storage.json_value('context', 'ask_submission.key')} = ? LIMIT 1""",
                (args.id, args.by, key),
            ).fetchone()
            if saved is None:
                return
            if ledger.event_context(saved).get("ask_submission") != identity:
                raise RequestError("This request key was already used for a different Decision send.", 409)
            response = {
                "receipt": f"{projects.row_reference(task)} · {ledger.TRANSITIONS[command][2]}",
                "ask_policy": ask_write_policy(connection, task, args.by, args.on, ledger.timestamp()),
            }
            if actor["kind"] == "agent" and task["event_id"] == saved["id"]:
                response["decision_delivery"] = decision_delivery(actor, task, args.on)
            response.update(ask_receipt(connection, args.by, args.on, "decision", saved["id"],
                                        retry=True, scheduled=bool(schedule)))
            raise DecisionAskReplay(response)

        def before_save(connection, task, context, now):
            if context.get("human_wait"):
                if TRANSITION_OVERRIDE_FIELDS & data.keys():
                    raise RequestError("Only a Decision send takes an Ask override.")
                return
            capacity.require_enabled(connection, projects.row_project(task), getattr(args, ledger.ASK_PRIORITY_FIELD, None))
            if schedule:
                context["ask_schedule"] = schedule
            elif command == "redirect-decision":
                previous_row = capacity.snapshot(connection, task["waiting_on"])["rows"].get(f"decision:{task['event_id']}")
                if previous_row:
                    context["ask_schedule"] = {k: previous_row[k] for k in capacity.FIELDS}
                    context[ledger.ASK_PRIORITY_FIELD] = previous_row["priority"]
            context[ask_policy.PROJECT_FIELD] = projects.row_project(task)
            if identity is not None:
                context["ask_submission"] = identity
            previous = context.get("request_event_id") if command == "redirect-decision" else None
            if reason := check_pending_ask(connection, task, args.on, data, replacing_decision=previous):
                context[ask_policy.OVERRIDE_REASON] = reason

        def after_save(connection, task, context, now):
            if not context.get("human_wait"):
                args.saved_ask_policy = ask_write_policy(connection, task, args.by, args.on, now)
                event_id = ledger.get_task(connection, args.id)["event_id"]
                request_reviews.schedule(connection, projects.row_project(task), "decision", event_id, now, data)
                args.ask_receipt = ask_receipt(connection, args.by, args.on, "decision", event_id,
                                               scheduled=bool(schedule))

        args.before_decision_ask = before_save
        args.after_decision_ask = after_save
        return retry

    def external_wait_ticket(connection, task, note, *, reason="", reviewer=None):
        # Count before lookup. A second reference must not be silently dropped
        # because it is missing, restricted, or already finished.
        keys = set(references.ticket_keys(f"{note}\n{reason}", urlsplit(base)))
        if len(keys) != 1:
            return None
        prefix, number = keys.pop()
        source = projects.row_project(task)
        if not 0 < number <= projects.MAX_ID or not ring1.visible(connection, prefix, actor_key()):
            return None
        try:
            target = query(connection).visible_dependency_ticket(projects.resolve(connection, f"{prefix}-{number}"))
        except LookupError:
            return None
        if target is None or target["id"] == task["id"] or target["state"] == "done":
            return None
        project = projects.row_project(target)
        if (ring1.crosses_private_boundary(connection, source, project)
                or projects.archived_at(connection, project) is not None
                or (source != project and (g.get("local_dri") or g.get("external_agent")))
                or any(not ring1.visible(connection, project, key) for key in (task["dri"], reviewer) if key)):
            return None
        return projects.row_reference(target)

    def mutate(command, actor, data, *, guard=None, peer_content_action=None, **fields):
        args = Namespace(command=command, by=actor["ledger_key"], force_text=force_text(data),
                         resource_roster=project_roster, **fields)
        args.signed_wake_recovery = (command in ("start", "update", "done", "wait", "resume", "park")
                                     and native_signed_work("advance-task", actor))
        args.track_decision_pickup = command == "start" and args.signed_wake_recovery and compatible_answer_reads()
        pickup_guidance = {}

        def authorize(connection):
            if command in tasks_recurring.EDITS - {"recurring-add"} or command == "complete-recurring-review":
                schedule_project = require_visible_schedule(args.id)
                require_active_project(connection, schedule_project)
                return schedule_project
            project = getattr(args, "project", None)
            if project is None and getattr(args, "id", None) is not None:
                project = require_visible_task(connection, args.id)
                if project is not None and command in (
                    "edit", "tag", "checklist", "priority", "log", "unassign", "reassign",
                    "link-source", "link-reference", "delegate",
                ):
                    task = ledger.get_task(connection, args.id)
                    # The acknowledgment callback checks ownership and the outstanding
                    # response in this transaction. Keep other Activity writes locked.
                    done_ack = (command == "log" and task["display_state"] == "done"
                                and fields.get("acknowledge_response") is done_evidence.acknowledge
                                and fields["response_ref"].startswith(("ask:", "decision:"))
                                and fields.get("watcher_measurements") is None
                                and merges.merge_details(fields.get("details")) is None)
                    if not done_ack:
                        require_ticket_editable(task)
                if project is not None and (
                    command == "ticket-recurrence" and args.change != "complete"
                    or command == peer_asks.COMMAND and args.change == "create"
                ):
                    require_ticket_editable(ledger.get_task(connection, args.id))
            if project is None and getattr(args, "run", None) is not None:
                row = connection.execute(
                    "SELECT task_id, worker, role FROM worker_runs WHERE id = ?", (args.run,),
                ).fetchone()
                if external := g.get("external_agent"):
                    if row is None or row["worker"] != args.by or row["role"] != "review":
                        raise NotFound()
                    reviews = query(connection).actionable_reviews(
                        args.by, before=args.run + 1, limit=1, project=external["project"],
                        task_id=row["task_id"], unlinked=True,
                    )["items"]
                    if not reviews or reviews[0]["id"] != args.run:
                        raise NotFound()
                if row is not None:
                    project = require_visible_task(connection, row["task_id"])
                    if command == "worker-start":
                        require_ticket_editable(ledger.get_task(connection, row["task_id"]))
            if project is None:
                return
            require_visible_project(connection, project)
            if command == "add" and "request_key" in data and not project_writer_in_scope(actor, project):
                raise RequestError("You do not have permission to create tickets in this project.", 403)
            if command == "add" and (data.get("origin") is not None or actor["kind"] == "agent"):
                field = next((item for item in ticket_fields.definitions(connection, project)
                              if item["key"] == "origin" and item["kind"] == "choice"), None)
                if data.get("origin") is not None:
                    if field is None:
                        raise RequestError("This project has no origin choice field.")
                    try:
                        args.origin_value = ticket_fields.validate_value(
                            field, data["origin"], "declared", None, None, "Selected by the ticket creator.",
                        )
                    except ValueError as error:
                        raise RequestError(str(error)) from error
                elif field:
                    pickup_guidance["origin_advisory"] = (
                        f"{field['label']} is unset. {field['prompt']} "
                        "Use set-ticket-field with field origin, method declared and a basis. "
                        f"Choices: {', '.join(field['choices'])}."
                    )
            if command == "add" and "origin_ticket" in data:
                origin = text(data, "origin_ticket", maximum=32)
                if "-" not in origin:
                    raise RequestError("Use a ticket key for origin_ticket.")
                args.origin = relationship_task(connection, actor, task_number(origin))
                if args.origin.record_kind != "ticket":
                    raise RequestError("Choose a work ticket as the origin.")
                require_same_ring(connection, project, args.origin.project)
                require_active_project(connection, args.origin.project)
                if not project_writer_in_scope(actor, project):
                    raise RequestError("You do not have permission to create a follow-up.", 403)
            if command not in ("watch", "unwatch"):
                if (number := getattr(args, "id", None)) is not None:
                    require_editable_archive_state(connection, number, project=project)
                else:
                    require_active_project(connection, project)
            if g.get("external_agent") and getattr(args, "id", None) is not None:
                if ledger.get_work_task(connection, args.id)["dri"] != args.by:
                    raise RequestError("Only the assigned external agent can advance this ticket.", 403)
            if getattr(args, "reviewed_event", None) is not None:
                task = ledger.get_work_task(connection, args.id)
                registration = ledger.event_context(task).get("readiness")
                if registration:
                    require_visible_task(connection, registration["source_id"])
            if getattr(args, "review_wait", None) is not None:
                task = ledger.get_work_task(connection, args.id)
                context = ledger.event_context(task)
                if task["dri"] != args.by:
                    raise RequestError("Only the ticket owner can record preparation from a wait review.", 403)
                if (task["state"] != "waiting" or task["event_id"] != args.review_wait
                        or context.get("peer_ask_ticket") or ledger.ticket_blocker(task)
                        or connection.execute(
                            "SELECT 1 FROM attention_wait_links WHERE event_id = ? AND ready_event_id IS NULL",
                            (task["event_id"],),
                        ).fetchone()):
                    raise RequestError("This wait has changed or has a linked request. Review the current ticket.", 409)
            for recipient in (getattr(args, "dri", None), getattr(args, "worker", None), getattr(args, "peer_recipient", None),
                              getattr(args, "maintenance_owner", None), *(getattr(args, "maintenance_members", None) or ())):
                if recipient:
                    require_ring_member(connection, project, recipient)
            if command == "withdraw-decision" and "request_id" in data:
                current = ledger.get_work_task(connection, args.id)
                if current["event_id"] != integer(data["request_id"], "request ID"):
                    raise RequestError("The Decision changed. Refresh before withdrawal.", 409)
            if command in ("assign-human", "redirect-decision") or fields.get("human_wait"):
                require_ring_member(connection, project, args.on)
            if (prompt_id := getattr(args, "feedback_prompt_id", None)) is not None:
                import tasks_feedback

                task = ledger.get_work_task(connection, args.id)
                if task["dri"] != args.by:
                    raise RequestError("Only the ticket owner can wait for Feedback.", 403)
                if tasks_feedback.prompt(connection, args.id).get("prompt_id") != prompt_id:
                    raise RequestError("Read the current open Feedback prompt on this ticket and select it again.", 409)
            if (request_id := getattr(args, "attention_request_id", None)) is not None:
                task = ledger.get_work_task(connection, args.id)
                request = connection.execute(f"""
                    SELECT task_id, recipient FROM attention_requests AS request
                    WHERE id = ? AND handled_at IS NULL AND canceled_at IS NULL AND (
                        (task_id = ? AND sender = ? AND {team_ask_scope("request", "?")})
                        OR (recipient <> '' AND {ask_policy.ASK_REQUEST}
                            AND (unblocks_task_id = ? OR (unblocks_task_id IS NULL AND task_id = ? AND sender = ?)))
                    )
                """, (request_id, args.id, args.by, project, args.id, args.id, args.by)).fetchone()
                if (args.by != task["dri"] or request is None
                        or (not request["recipient"] and not can_author_team_ask(connection, actor, project))):
                    raise RequestError("Use a Question assigned to the human or link an open request for this ticket.")
                if request["recipient"]:
                    require_same_ring(connection, project, require_visible_task(connection, request["task_id"]))
                    require_ring_member(connection, project, request["recipient"])
                else:
                    args.team_ask_wait = True
            if (review_run := getattr(args, "review_run", None)) is not None:
                row = connection.execute("SELECT task_id FROM worker_runs WHERE id = ?", (review_run,)).fetchone()
                if row is not None:
                    require_same_ring(connection, project, require_visible_task(connection, row["task_id"]))
            if ring1.private(connection, project) and (
                getattr(args, "stamp_review", None) or getattr(args, "manual_review", None)
                or command == "link-source" and getattr(args, "kind", None) == "github"
            ):
                raise RequestError("Use in-board reviews and notes for Ring 1 work.", 409)
            if command == "wait" and fields.get("recheck_at") and args.on and not args.automation:
                source = ledger.get_work_task(connection, args.id)
                if target := external_wait_ticket(connection, source, args.note, reason=args.force_reason):
                    if ledger.defer_time(args.recheck_at)["defer_until"] <= ledger.timestamp():
                        raise RequestError("Choose a future time to recheck the forced wait.", 409)
                    args.blocked_by, args.on, args.recheck_at = target, None, None
            for name in ("blocked_by", "prerequisite_ticket", "related"):
                if reference := getattr(args, name, None):
                    require_same_ring(connection, project, reference_project(connection, reference))
            if command == "wait" and getattr(args, "forced_agent_wait", False):
                task = ledger.get_work_task(connection, args.id)
                require_ring_member(connection, project, args.on)
                if args.on == task["dri"]:
                    raise RequestError("The ticket cannot wait on its own owner.", 409)
                if peer_asks.current_wait(connection, task):
                    raise RequestError("Resolve the current linked peer request before replacing this wait.", 409)
            if command == "wait" and wait_verifier.needs_review(
                connection, project, blocker=getattr(args, "blocked_by", None),
                step=getattr(args, "blocked_by_step", None),
                recheck_at=getattr(args, "recheck_at", None),
            ):
                if args.blocked_by is not None and args.blocked_by_step is None and args.recheck_at is None:
                    blocker = ledger.get_work_task(connection, projects.resolve(connection, args.blocked_by))
                    if guidance := ledger.done_wait_activity_guidance(connection, blocker):
                        raise RequestError(f"{guidance} Submit an independent wait review proposal to override.", 409)
                raise RequestError("Submit the exact independently reviewed wait attempt.", 409)
            for _, url in links:
                if related := internal_link_project(connection, url):
                    require_visible_project(connection, related)
                    require_same_ring(connection, project, related)
            if guard is not None:
                guard(connection)
            if command == "park" and "defer_minutes" in fields and args.defer_until is None:
                try:
                    due = datetime.fromisoformat(ledger.timestamp()) + timedelta(minutes=args.defer_minutes)
                except OverflowError as error:
                    raise RequestError("Choose a duration within the supported date range.") from error
                args.defer_until = due.isoformat().replace("+00:00", "Z")
                pickup_guidance["defer_until"] = args.defer_until
            if command == "start" and actor["kind"] == "agent" and args.wake_member is None:
                task = ledger.get_work_task(connection, args.id)
                if (task["dri"] == args.by and task["state"] == "ready"
                        and not ledger.task_goal_kind(connection, args.id)):
                    work = {"kind": "ready", "id": args.id, "key": projects.row_reference(task)}
                    pickup_guidance.update(offered_work_prompt(connection, work))
            if (command == peer_asks.COMMAND and args.change == "create"
                    and project in peer_review_advisory_projects
                    and (args.review_run or args.manual_review or args.stamp_review)):
                pickup_guidance["peer_review_advisory"] = peer_asks.REVIEW_ADVISORY
            if retry_decision is not None:
                retry_decision(connection)
                if getattr(args, "decision_request_key", None):
                    confirm_ask_text(connection, project, data, "note")
                    if args.reason is not None:
                        confirm_ask_text(connection, project, data, "reason")
            return project

        args.authorize = authorize
        if command == "wait":
            def check_blocker(connection, task, blocker, step):
                project = projects.row_project(task)
                supplied = bool({"blocker_event", "blocked_action"} & data.keys())
                required = (actor["kind"] == "agent"
                            and workflow_settings.effective(connection, project)["wait_evidence_required"])
                if not supplied and not required:
                    return {"wait_override_reason": args.force_reason} if fields.get("recheck_at") else {}
                if projects.archived_at(connection, projects.row_project(blocker)) is not None:
                    raise RequestError("Choose a dependency in an active project.", 409)
                if blocker["display_state"] in ("done", "closed") or (step and (step["checked"] or step["outcome"])):
                    raise RequestError("This dependency is complete. Continue the next action.", 409)
                if not {"blocker_event", "blocked_action"} <= data.keys():
                    prompt = agent_guidance.project_prompt(connection, project, tasks_guidance.WAIT)["prompt"]
                    raise RequestError(
                        f"{prompt} Supply blocked_action (--blocked-action) and blocker_event (--blocker-event) "
                        "from the blocking ticket’s current event_id.", 409,
                    )
                event = integer(data["blocker_event"], "blocker_event")
                if event != blocker["event_id"]:
                    raise RequestError("Read the selected blocking ticket again. Its current event must match blocker_event.", 409)
                action = text(data, "blocked_action", maximum=400)
                if step and not fields.get("blocked_by_step_label"):
                    raise RequestError("Supply the checked step label with --blocked-by-step-label.", 409)
                return {"wait_evidence": {"blocker_event": event, "blocked_action": action, "resume_owner": task["dri"]}}

            args.check_blocker = check_blocker
        if command in ("done", "close") and actor["kind"] == "agent":
            args.confirm_done = done_evidence.confirm
        if command == "done":
            args.verify_done = lambda connection, task, args, links: done_verifier.done(
                connection, task, args, links, check_reviewer=lambda db, reviewer, item: require_done_reviewer(
                    db, actor, reviewer, item,
                ),
            )
        if getattr(args, "reviewed_event", None) is not None:
            args.readiness_scope = lambda connection: query(connection).current_visible_tasks()
        direct_ask = command in ("assign-human", "redirect-decision") and not fields.get("human_wait")
        if command in (*ledger.PROJECT_WRITER_TRANSITIONS, "close", "reopen"):
            args.force_reason = transition_force_reason(data)
            args.can_transition = lambda connection, task: can_collaborate_on_transition(connection, actor, task)
        elif peer_content_action is not None:
            args.confirm_peer_content = lambda connection, task: confirm_peer_content(
                connection, actor, task, peer_content_action, data,
            )
        elif not direct_ask and TRANSITION_OVERRIDE_FIELDS & data.keys():
            raise RequestError("This action does not take a transition override.")
        if command in ("edit", "tag", "checklist", "link-reference") or fields.get("decision"):
            args.can_edit_content = lambda connection, task: can_edit_shared_content(
                connection, actor, task, projects.row_project(task),
            )
        elif command == "log":
            args.can_edit_content = lambda connection, task: can_write_knowledge(
                connection, actor, projects.row_project(task),
            )
        if command == "transfer":
            def project_collaboration(connection, task):
                project = projects.row_project(task)
                require_person(args.dri, task_id=task["id"])
                return can_collaborate_on_ticket(connection, actor, task, project)
            args.project_collaboration = project_collaboration
        if command == "reassign":
            def can_reassign(connection, task):
                if not project_writer_in_scope(actor, projects.row_project(task)):
                    return False
                if linked_peer_wait(connection, task):
                    raise RequestError("Resolve the linked peer request before reassigning this ticket.", 409)
                return True

            args.can_reassign = can_reassign
        links = one_link(data)
        if command == "add" and "request_key" in data:
            key = ask_request_key(data)
            if not key:
                raise RequestError("Provide a request key or omit it.")
            args.create_intent = ticket_creates.Intent.from_request(key, args, data, links)
        if any(field in data for field in ledger.REVIEW_FIELDS):
            if command != "assign-human" or not direct_ask:
                raise RequestError("Use review rationale only when sending a Decision.")
            args.review_rationale = review_rationale(data)
        retry_decision = prepare_decision_ask(command, actor, args, links, data) if direct_ask else None
        decision_write = direct_ask or fields.get("human_wait")
        previous = ledger.find_task(db(), args.id) if decision_write else None
        try:
            committed_events = [] if push_delivery else None
            receipt = ledger.save_task(db(), args, links, committed_events=committed_events)
        except DecisionAskReplay as replay:
            return replay.response
        except (RequestError, ledger.DuplicateSource, ledger.TransitionConfirmationRequired, ledger.TextLengthConfirmationRequired,
                ledger.ParkLimitExceeded, ledger.ParkAdvisoryConfirmationRequired, peer_asks.DeliveryConfirmationRequired):
            raise
        except ledger.DependencyCycle as error:
            raise wait_cycle_conflict(actor, error.path) from error
        except PermissionError as error:
            raise RequestError(str(error), 403) from error
        except ValueError as error:
            raise RequestError(str(error), 409) from error
        for task_id, event_id in committed_events or ():
            push_delivery.submit("watched", task_id, event_id)
        result = {"receipt": receipt, **pickup_guidance}
        if getattr(args, "registration_handle", None):
            result.update(run_id=f"W-{args.run}", status=args.run_status)
        if command == "add":
            result["key"] = args.created_key
        if watch := getattr(args, "source_watch", None):
            result["source_watch"] = watch
        if watch := getattr(args, "release_watch", None):
            result["release_watch"] = watch
        if advisory := getattr(args, "relationship_advisory", None):
            result["relationship_advisory"] = advisory
        if advisory := getattr(args, "completion_link_advisory", None):
            result["completion_link_advisory"] = advisory
        if advisory := getattr(args, "assignment_advisory", None):
            result["assignment_advisory"] = advisory
        if policy := getattr(args, "saved_ask_policy", None):
            result["ask_policy"] = policy
            result.update(args.ask_receipt)
        if ticket := getattr(args, "recurring_ticket", None):
            result["ticket"] = ticket
        if event := getattr(args, "resolved_event_id", None):
            result.update(answer_event_id=event, resolved_by=args.by)
        if selection := getattr(args, "resolved_selections", None):
            result.update(selected_choices=selection, note=args.resolved_answer_note)
        if event := getattr(args, "wake_start_event", None):
            result.update(start_event_id=event, wake_member=args.wake_member)
        if decision_write and previous:
            current = ledger.find_task(db(), args.id)
            if (current and current["state"] == "human_review" and current["event_id"] != previous["event_id"]
                    and current["waiting_on"] == args.on and decision_sender(db(), current) == actor["ledger_key"]):
                if delivery := publish_assigned_question(actor, current):
                    result["decision_delivery"] = delivery
        return result

    def publish_assigned_question(actor, task):
        delivery = decision_delivery(actor, task, task["waiting_on"]) if actor["kind"] == "agent" else None
        if (push_delivery and not ring1.private(db(), projects.row_project(task))
                and (delivery or {}).get("destination", "taskboard") == "taskboard"):
            push_delivery.submit("decision", task["id"], task["event_id"])
        return delivery

    def change_maintenance(actor, data, project, *, encoded_members=False):
        owner = text(data, "owner", optional=True, maximum=160)
        hours = data.get("cadence_hours")
        state = text(data, "state", optional=True, maximum=6)
        if state is not None and state not in ("active", "paused"):
            raise RequestError("Choose active or paused.")
        members = text(data, "members", optional=True) if encoded_members else data.get("members")
        if members is not None:
            try:
                if encoded_members:
                    members = json.loads(members)
                if not isinstance(members, list) or any(
                    not isinstance(member, str) or not 0 < len(member.strip()) <= 160 for member in members
                ):
                    raise ValueError
                members = [member.strip() for member in members]
            except ValueError:
                raise RequestError("Provide a roster as a JSON array of ledger keys.") from None
        return mutate(
            maintenance.WRITE, actor, data, project=project, maintenance_owner=owner,
            maintenance_hours=integer(hours, "Cadence hours") if hours is not None else None,
            maintenance_next_at=text(data, "next_at", optional=True, maximum=40),
            maintenance_state=state, maintenance_members=members, clear_members=False,
        )

    def require_visible_schedule(number):
        row = db().execute(
            """SELECT COALESCE(managed.project, definition.project_prefix, local.project, ?) AS project
               FROM recurring_definitions AS definition
               LEFT JOIN project_maintenance AS managed ON managed.definition_id = definition.id
               LEFT JOIN local_dris AS local ON local.actor = definition.owner
               WHERE definition.id = ?""", (projects.default_project(db()), number),
        ).fetchone()
        if row is not None:
            require_visible_project(db(), row["project"])
            return row["project"]
        return None

    def recurring_write_reference(data):
        ticket = text(data, "ticket", optional=True, maximum=80)
        identifier = data.get("id")
        if (ticket is None) == (identifier is None):
            raise RequestError("Provide either the recurring ticket or the historical definition ID.")
        return identifier, ticket

    def change_recurring(actor, data, identifier, *, ticket=None):
        change = text(data, "change", maximum=10)
        if change not in ("pause", "resume", "cancel", "adopt", "move"):
            raise RequestError("Choose pause, resume, move, cancel, or adopt.")
        reject_recurrence_note(change, data)
        if "note" in data:
            raise RequestError("Remove note from this recurrence action.")
        next_at = text(data, "next_at", optional=True, maximum=40)
        if (change in ("resume", "move")) != (next_at is not None):
            raise RequestError("Supply next_at only when resuming or moving a definition.")
        if ticket is not None:
            if change == "adopt":
                raise RequestError("Adopt an unbound definition by its historical ID.")
            return mutate("ticket-recurrence", actor, data, id=task_number(ticket), change=change, next_at=next_at)
        number = record_id(identifier, "R-", "Recurring ID")
        return mutate(f"recurring-{change}", actor, data, id=number, next_at=next_at)

    def change_ticket_recurrence(actor, number, data):
        change = text(data, "change", maximum=10)
        if change not in ("enable", "pause", "resume", "cancel", "disable", "complete", "move"):
            raise RequestError("Choose enable, pause, resume, move, cancel, disable, or complete.")
        reject_recurrence_note(change, data)
        if ledger.task_goal_kind(db(), number) is not None:
            if change == "move":
                if "id" not in data or data.keys() - {"id", "change", "schedule_id", "next_at"}:
                    raise RequestError("Supply only the schedule ID and next time for a Goal move.")
                principal = actor["ledger_key"]
                schedule_id = text(data, "schedule_id", maximum=80)
                target = goal_schedule_instant(data, "next_at")
                with tasks_storage.write(db()) as connection:
                    goal = visible_outcome_goal(connection, principal, None, ticket=data["id"], writing=True)
                    if goal["owner"] != principal:
                        raise RequestError("Only the Goal owner can move its next run.", 403)
                    now = goal_outcomes.outcome_timestamp()
                    try:
                        following = goal_outcomes.move_next(connection, goal, principal, schedule_id, target, now)
                    except (ValueError, OverflowError) as error:
                        raise RequestError(str(error), 409) from error
                    audit.record(connection, scope="private", actor=principal, operation="move-goal-run",
                                 record_type="goal_schedule", record_id=schedule_id, at=ledger.timestamp())
                    ledger.bump_revision(connection, goal["project"])
                    return {"receipt": f"{data['id']} · Next run {target}", "next_at": target,
                            "schedule_id": schedule_id, "following_at": following}
            if change == "disable":
                raise RequestError("Only recurring work tickets can use this conversion.")
            if change == "complete":
                raise RequestError("Start the goal and record its outcome on the goal ticket.")
            enabled_fields = {"review_time", "cadence_hours", "next_at"} if change == "enable" else set()
            if data.keys() - {"id", "change"} - enabled_fields:
                raise RequestError("Supply the daily time or interval and first Review time only when enabling a schedule.")
            hours = integer(data["cadence_hours"], "Cadence hours") if "cadence_hours" in data else None
            first = text(data, "next_at", optional=True, maximum=40)
            saved = save_goal_schedule(
                actor["ledger_key"], number, change, data.get("review_time"), cadence_hours=hours, next_at=first,
            )
            state = {"active": "active", "paused": "paused", None: "unset"}[saved["state"]]
            return {**saved, "receipt": f"{saved['ticket']} · Goal reminder {state}"}
        optional = {"move": {"next_at"}, "enable": {"cadence_hours", "next_at"}, "resume": {"cadence_hours", "next_at"},
                    "complete": {"note", "details", "url", "label", "force_text", "review_ready_event_id"}}
        if data.keys() - {"id", "change"} - optional.get(change, set()):
            raise RequestError("Remove fields that do not apply to this recurrence action.")
        fields = {}
        if change in ("enable", "resume", "move"):
            fields["next_at"] = text(data, "next_at", maximum=40)
            if change == "enable" or "cadence_hours" in data:
                fields["cadence_hours"] = integer(data.get("cadence_hours"), "Cadence hours")
        if change == "complete":
            fields = recurring_completion_fields(data)
        return mutate("ticket-recurrence", actor, data, id=number, change=change, **fields)

    def reject_recurrence_note(change, data):
        if change in ("pause", "cancel") and "note" in data:
            raise RequestError(tasks_recurring.state_note_hint(change))

    def recurring_completion_fields(data):
        fields = activity_text(data, "done")
        if "review_ready_event_id" in data:
            fields["review_ready_event_id"] = integer(data["review_ready_event_id"], "Review Ready event ID")
        return fields

    def complete_recurring(actor, identifier, data, *, ticket=None):
        fields = recurring_completion_fields(data)
        if ticket is not None:
            return mutate("ticket-recurrence", actor, data, id=task_number(ticket), change="complete",
                          **fields)
        number = record_id(identifier, "R-", "Recurring ID")
        return mutate("complete-recurring-review", actor, data, id=number, **fields)

    def ownership_guard(number, data, action):
        supplied = data.keys() & OWNERSHIP_CONDITIONS.keys()
        if not supplied:
            return None
        if action not in ("handoff", "reassign"):
            raise RequestError("Use ownership conditions only with handoff or reassign.")
        if supplied != OWNERSHIP_CONDITIONS.keys():
            raise RequestError("Supply expected_owner, expected_state and expected_event_id together.")
        owner = data["expected_owner"]
        if owner != "":
            owner = text(data, "expected_owner", maximum=160, strip=False)
        state = text(data, "expected_state", maximum=32, strip=False)
        if state not in ledger.STATES:
            raise RequestError("Use the exact expected_state from the ticket.")
        event = integer(data["expected_event_id"], "Expected event ID")

        def check(connection):
            # Re-read under save_task's writer lock. A Start may have committed since dispatch.
            current = ledger.get_work_task(connection, number)
            if (current["dri"], current["state"], current["event_id"]) != (owner, state, event):
                raise RequestError("This ticket changed. Read it again before transferring ownership.", 409)

        return check

    def change_ownership(actor, number, data):
        task = ledger.find_task(db(), number)
        if task is None:
            raise NotFound()
        action = text(data, "action", maximum=20)
        project = projects.row_project(task)
        manager = projects.manages(db(), project, actor["ledger_key"])
        if action == "reassign":
            if not (manager or project_writer_in_scope(actor, project)):
                raise RequestError("Reassign requires write access to this project.", 403)
        elif not manager and not (action == "reopen" and can_collaborate_on_transition(db(), actor, task)):
            raise RequestError("Only this project's manager can change task ownership.", 403)
        if action not in ledger.OWNERSHIP_ACTIONS:
            raise RequestError("Choose unassign, reassign, or reopen.")
        reason = writing_text(data, "reason")
        if action == "unassign":
            if "owner" in data:
                raise RequestError("Omit owner when clearing an assignment.")
            owner = None
        elif action == "reassign":
            owner = require_person(text(data, "owner", maximum=160), task_id=number)
        elif "owner" in data:
            if not manager and data["owner"] != task["dri"]:
                raise RequestError("Only this project's manager can choose a different owner when reopening.", 403)
            owner = None if not manager else require_person(text(data, "owner", maximum=160), task_id=number)
        else:
            owner = None
        review = {}
        if "review_action" in data or "expected_event" in data:
            step = text(data, "review_action", maximum=16)
            if action != "reassign" or step not in ("review", "changes", "approve"):
                raise RequestError("Use reassign with review, changes or approve.")
            if actor["kind"] != "agent":
                raise RequestError("A review handoff requires an agent owner.", 403)
            require_person(owner, "agent", task_id=number)
            review = dict(review_action=step, expected_event=integer(data.get("expected_event"), "expected_event"))
        return mutate(action, actor, data, id=number, note=reason, dri=owner,
                      guard=ownership_guard(number, data, action), **review)

    def close_ticket(actor, number, data):
        related = text(data, "related", optional=True, maximum=28)
        if related and g.get("local_dri") is not None:
            task_number(related)
        return mutate("close", actor, data, id=number, note=text(data, "reason", maximum=180),
                      related=related, check=(), verified_by=text(data, "verified_by", optional=True),
                      remaining=text(data, "remaining", optional=True))

    def edit_ticket(actor, number, data):
        clear = data.get("clear_brief", False)
        if not (clear is True or clear is False or clear in ("true", "false")):
            raise RequestError("clear_brief must be true or false.")
        return mutate("edit", actor, data, id=number, note=writing_text(data, "reason"),
                      title=data.get("title"), brief=data.get("brief"),
                      clear_brief=clear is True or clear == "true", peer_content_action="edit-task-details")

    def set_ticket_field(actor, number, data):
        key = text(data, "field", maximum=32)
        method = text(data, "method", maximum=16)
        basis = text(data, "basis", maximum=240)
        links = one_link(data)
        with tasks_storage.write(db()) as connection:
            task = ledger.find_task(connection, number)
            if task is None or ledger.is_knowledge(task):
                raise NotFound()
            project = projects.row_project(task)
            require_visible_project(connection, project)
            require_editable_archive_state(connection, number)
            if not can_edit_shared_content(connection, actor, task, project, allow_locked=True):
                raise RequestError("This ticket requires project write access.", 403)
            for _, url in links:
                require_same_ring(connection, project, internal_link_project(connection, url))
            field = next((item for item in ticket_fields.definitions(connection, project) if item["key"] == key), None)
            if field is None:
                raise RequestError("This field is not configured for the ticket's project.", 404)
            try:
                value = ticket_fields.validate_value(
                    field, data.get("value"), method, text(data, "coverage", optional=True, maximum=16),
                    text(data, "currency", optional=True, maximum=3), basis,
                )
            except ValueError as error:
                raise RequestError(str(error)) from error
            if method in ("measured", "estimated") and not links:
                raise RequestError("Link the ticket-level evidence for this value.")
            prior = ticket_fields.saved_values(connection, number, project=project).get((key, field["kind"]))
            if (prior is not None and all(prior[name] == item for name, item in value.items())
                    and prior["links"] == [list(link) for link in links]):
                event = prior["event_id"]
            else:
                metering_evidence = (
                    method != "unknown" and ticket_fields.DONE_METERING_KINDS.get(key) == field["kind"]
                )
                if not metering_evidence:
                    require_ticket_editable(task)
                last = {"supersedes": prior["event_id"]} if prior is not None else {}
                event = ledger.record(
                    connection, number, "log", actor["ledger_key"], task["state"], "Recorded a ticket field.", None, [],
                    {"audit": {"action": ticket_fields.ACTION, **last}},
                )
                ticket_fields.save_receipt(connection, event, project, value, links)
                ledger.bump_revision(connection, project)
        return {"receipt": f"{projects.row_reference(task)} · Ticket field recorded", "event_id": event, "field": value}

    def rollout_stages(data):
        items = data["stages"]
        if isinstance(items, str):
            items = array_arg(data, "stages")
        if not isinstance(items, list) or len(items) > 20:
            raise RequestError("Provide an ordered array of up to 20 rollout stages.")
        stages = []
        for item in items:
            if not isinstance(item, dict) or item.keys() - {"resource_type", "display_name", "status"}:
                raise RequestError("Provide a resource type, display name and optional status for each stage.")
            status = item.get("status", "planned")
            if not isinstance(status, str) or status not in rollouts.ACTIVE | rollouts.TERMINAL | {"planned"}:
                raise RequestError("Choose Planned, Active, Blocked, Completed, or Rolled back for each stage.")
            stages.append({
                "resource_type": text(item, "resource_type", maximum=160),
                "display_name": text(item, "display_name", maximum=240),
                "status": status,
            })
        return stages

    def set_rollout_status(actor, number, data):
        status = text(data, "status", maximum=16)
        if status not in rollouts.ACTIVE | rollouts.TERMINAL:
            raise RequestError("Choose Active, Blocked, Completed, or Rolled back.")
        owner = text(data, "owner", maximum=160)
        active = status in rollouts.ACTIVE
        outcome = writing_text(data, "outcome", optional=active and status != "blocked")
        blocker = writing_text(data, "blocker", optional=status != "blocked")
        links = one_link(data)
        if not active and not links:
            raise RequestError("Link the evidence of intended coverage or rollback.")
        now = ledger.timestamp()
        check_at = None
        if active:
            if "at" in data or "time_zone" in data:
                if "next_check_at" in data:
                    raise RequestError("Choose a local check time or a check time with a UTC offset.")
                next_check = local_defer_time(data)
            else:
                next_check = data.get("next_check_at")
            try:
                check_at = rollouts.due_time(next_check, now)
            except ValueError as error:
                raise RequestError(str(error)) from error
        value = {
            "status": status, "owner": owner, "outcome": outcome,
            "blocker": blocker if status == "blocked" else None, "next_check_at": check_at,
            **{field: writing_text(data, field) for field in (
                "current_audience", "intended_audience", "expansion_criteria", "rollback_criteria",
            )},
        }
        with tasks_storage.write(db()) as connection:
            task = ledger.find_task(connection, number)
            if task is None or ledger.is_knowledge(task) or ledger.task_goal_kind(connection, number) or peer_asks.find(connection, number):
                raise NotFound()
            project = projects.row_project(task)
            require_visible_project(connection, project)
            previous = rollouts.get(connection, number)
            key = actor["ledger_key"]
            if not can_edit_shared_content(connection, actor, task, project) and (
                previous is None or previous["owner"] != key
            ):
                raise RequestError("This ticket requires project write access.", 403)
            if task["state"] in ("done", "closed"):
                raise RequestError("Choose an open release ticket.", 409)
            value["owner"] = require_person(owner, task_id=number)
            if "stages" in data:
                value["stages"] = rollout_stages(data)
            elif previous and "stages" in previous:
                value["stages"] = previous["stages"]
            if "expected_event" in data:
                raw_event = data["expected_event"]
                expected_event = 0 if str(raw_event) == "0" else integer(raw_event, "rollout event ID")
                if expected_event != (previous["event_id"] if previous else 0):
                    raise RequestError("Rollout status changed. Refresh the ticket before editing.", 409)
            for _, url in links:
                require_same_ring(connection, project, internal_link_project(connection, url))
            event = ledger.record(
                connection, number, "log", key, task["state"], "Updated rollout status.", None, links,
                {"audit": {"action": rollouts.ACTION, "rollout": value}}, at=now,
            )
            rollouts.save(connection, number, event, previous, value, now)
            ledger.bump_revision(connection, project)
        return {"receipt": f"{projects.row_reference(task)} · Rollout status saved", "event_id": event, **value}

    def move_ticket(actor, reference, data):
        destination = project_filter({"project": text(data, "project", maximum=8)})
        key = actor["ledger_key"]
        with tasks_storage.write(db()) as connection:
            number = task_number(reference)
            task = ledger.find_task(connection, number)
            if task is None:
                raise NotFound()
            submitted_project, submitted_number = projects.identifier(reference)
            submitted_key = f"{submitted_project}-{submitted_number}"
            previous = projects.row_reference(task)
            if not (projects.manages(connection, submitted_project, key)
                    and projects.manages(connection, destination, key)):
                raise RequestError("Only a manager of both projects can move the ticket.", 403)
            require_visible_project(connection, destination)
            require_active_project(connection, submitted_project)
            require_active_project(connection, destination)
            require_same_ring(connection, projects.row_project(task), destination)
            if projects.row_project(task) == destination:
                return {"key": previous, "previous": submitted_key, "receipt": f"{previous} · Already in this project"}
            require_ticket_editable(task)
            if submitted_key != previous:
                raise RequestError("The ticket has since moved. Open its current key before moving it.", 409)
            if not movable_ticket(
                previous, knowledge=knowledge_records.is_maintained(connection, task),
                goal=ledger.task_goal_kind(connection, number), peer_request=peer_asks.find(connection, number),
            ):
                raise RequestError("Choose a regular work ticket to move.", 409)
            if ledger.has_live_ticket_recurrence(connection, number):
                raise RequestError("Cancel recurrence before moving this ticket to another project.", 409)
            if not move_assignment_allowed(connection, task["dri"], destination):
                raise RequestError("The current assignee cannot work in the destination project.", 409)
            if (projects.release_queue_enabled(submitted_project)
                    and releases.ticket_fields(connection, [number])[number]["queued_for_release"]):
                raise RequestError("Wait for this ticket's active release to finish before moving it.", 409)
            try:
                # A legacy completed ticket can leave Knowledge before it is moved.
                knowledge_records.set_maintenance_dri(connection, task, key, None)
                new_key = projects.move(connection, task, destination)
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            ledger.record(
                connection, number, "log", key, task["state"], f"Moved from {previous} to {new_key}.", None, [],
                {"audit": {"action": "move-project", "previous": previous, "current": new_key}},
            )
            ledger.bump_revision(connection, destination)
        return {"key": new_key, "previous": previous, "receipt": f"{new_key} · Moved from {previous}"}

    def edit_ticket_checklist(actor, number, data):
        change = text(data, "action", maximum=6)
        position = integer(data["position"], "Step number") if "position" in data else None
        return mutate("checklist", actor, {}, id=number, change=change, position=position,
                      label=text(data, "label", optional=True, maximum=240))

    def actor_profile(actor):
        key = actor["ledger_key"]
        return profiles.visible_by_keys(db(), [key], base)[key]

    def signed_image(data, field, *, optional=False):
        encoded = text(data, field, optional=optional, maximum=122880)
        try:
            return b64decode(encoded, validate=True) if encoded else None
        except (Base64Error, ValueError) as error:
            raise RequestError("Provide a Base64 encoded image.") from error

    def edit_profile(actor, *, role=None, short_role=None, description=None, avatar=None):
        key = actor["ledger_key"]
        if role is None and short_role is None and description is None and avatar is None:
            raise RequestError("Provide a board role, short role, description, or avatar.")
        try:
            with tasks_storage.write(db()) as connection:
                before = profiles.get(connection, key)
                if role is not None:
                    if not isinstance(role, str):
                        raise ValueError("Provide a board role as text.")
                    profiles.update_role(connection, key, role)
                if short_role is not None:
                    profiles.update_short_role(connection, key, short_role)
                if description is not None:
                    profiles.update_description(connection, key, description)
                if avatar is not None:
                    profiles.update_avatar(connection, key, avatar)
                after = profiles.get(connection, key)
                if any(before[field] != after[field] for field in ("role", "short_role", "description", "avatar_digest")):
                    audit.record(connection, scope="private", actor=key, operation="update-profile",
                                 record_type="profile", record_id=key, at=ledger.timestamp())
                    ledger.bump_revision(connection)
        except ValueError as error:
            raise RequestError(str(error)) from error
        return {"actor": actor_profile(actor)}

    def check_document_target(page):
        if not (local_readonly or portal_reader or (raft is not None and raft.identity() is not None)
                or (member_login is not None and member_login.actor() is not None)):
            return  # The generic shell still supports signing in to a private board.
        current_actor()
        g.checked_document = True
        if page in ("reports", "knowledge/graph"):
            # These pages handle unavailable projects using the viewer's visible-project list.
            return
        project = project_filter(request.args)
        try:
            if page.startswith(("tickets/", "knowledge/")):
                number = task_number(page.split("/", 1)[1])
                if project_for_task(db(), number) is None:
                    raise NotFound()
                if page.startswith("knowledge/") and portal_reader and actor_key() is None:
                    with tasks_storage.read(db()) as connection:
                        rows = query(connection).maintained_decision_rows(entry=number, limit=1)
                        if not rows:
                            raise NotFound()
            elif page.startswith("activity/events/"):
                identifier = integer(page.rsplit("/", 1)[1], "event ID")
                row = db().execute("SELECT task_id FROM events WHERE id = ?", (identifier,)).fetchone()
                if row is None or require_visible_task(db(), row["task_id"]) is None:
                    raise NotFound()
            elif page.startswith("schedules/") and actor_key() is not None:
                # Signed-out viewers get the same sign-in shell for every schedule ID.
                number = record_id(page.rsplit("/", 1)[1], "R-", "Recurring ID")
                if query().visible_schedule(number, actor_key(), project) is None:
                    raise NotFound()
        except RequestError as error:
            if error.status == 404:
                raise NotFound() from None
            raise

    @app.get("/")
    @app.get("/<board_page:page>")
    def index(page=None):
        published_knowledge = page == "public/knowledge" or bool(page and page.startswith("public/knowledge/"))
        if marketplace and not published_knowledge and raft.identity() is None:
            login = f"{base}/auth/login"
            if page is not None or request.query_string:
                target = quote(request.path, safe="/:") + (
                    "?" + request.query_string.decode("latin-1") if request.query_string else ""
                )
                if board_return_allowed(target):
                    login += "?" + urlencode({"return_to": target})
            return render_template_string(
                "<!doctype html><html lang='en'><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width, initial-scale=1'>"
                "<title>{{ branding.name }}</title>"
                "{% if branding.icon %}<link rel='icon' type='{{ branding.icon.mime_type }}' "
                "href='{{ branding.icon.href(prefix) }}'>{% endif %}"
                "<main><h1{% if branding.credit is not none %} style='overflow-wrap: anywhere'{% endif %}>"
                "{{ branding.name }}</h1>"
                "{% if branding.credit in ('below-name', 'both') %}"
                "<small role='img' aria-label='Powered by Taskboard'>Taskboard</small>{% endif %}"
                "<p>Manage tasks, decisions, and handoffs in your Raft Server.</p>"
                "<a href='{{ login }}'>Sign in with Raft</a></main>"
                "{% if branding.credit in ('footer', 'both') %}<footer>"
                "<a href='https://github.com/skyzh/taskboard'>Powered by Taskboard</a>"
                "</footer>{% endif %}</html>",
                login=login, branding=branding, prefix=prefix,
            )
        index_file = dist / "index.html"
        if page and not published_knowledge and (request.args.get("project") or page.startswith((
            "tickets/", "knowledge/", "activity/events/", "schedules/",
        ))):
            check_document_target(page)
        if not index_file.is_file():
            return jsonify(error=FRONTEND_BUILD_HELP), 503
        if page is None and branding.credit is None:
            return send_from_directory(dist, "index.html", max_age=0)
        document = index_file.read_bytes()
        if page is not None:
            # Nested entry points resolve relative assets and API requests from the configured mount.
            marker = b'<base href="./">'
            if marker not in document:
                return jsonify(error=FRONTEND_BUILD_HELP), 503
            mount = escape(prefix + "/", quote=True)
            document = document.replace(marker, f'<base href="{mount}">'.encode(), 1)
        if branding.credit is not None:
            document = branding.document(document, prefix)
        return send_file(BytesIO(document), download_name="index.html", max_age=0,
                         etag=sha256(document).hexdigest())

    @app.get("/site-icon")
    def site_icon():
        icon = branding.icon
        if icon is None:
            raise NotFound()
        return send_file(BytesIO(icon.content), mimetype=icon.mime_type, max_age=0, etag=icon.digest)

    @app.get("/assets/<path:asset>")
    def assets(asset):
        return send_from_directory(dist / "assets", asset)

    @app.get("/ask-sw.js")
    def ask_service_worker():
        if push_delivery is None:
            raise NotFound()
        return send_from_directory(dist, "ask-sw.js", max_age=0)

    @app.get("/healthz")
    def health():
        return {"status": "ok"}

    if postgres_runtime is not None:
        @app.get("/readyz")
        def postgres_readiness():
            db()
            return {"status": "ok"}, 200, {"Cache-Control": "no-store"}

    @app.get("/api/v1/session")
    def session():
        def baseline():
            return {"viewer_revision": viewer_revision(read_revision())} if request.args.get("revision") == "true" else {}

        attachments = {"attachments_enabled": attachment_storage is not None}
        team = {"capabilities": {"team_asks": True}}
        if member_login is not None:
            actor = g.actor = member_login.actor()
            return {"actor": actor_profile(actor) if actor else None,
                    "sign_in_available": True, "sign_in_provider": member_mode,
                    **registration_capability(actor), **({**attachments, **team, **baseline()} if actor else {})}
        if marketplace and raft.identity() is None:
            return {"actor": None, "sign_in_available": True}
        actor = current_actor()
        transport = baseline()
        if websocket_revisions:
            transport["websocket_revisions"] = True
        if actor is None:
            if portal_reader:
                return {
                    "actor": {"id": None, "name": "Portal reader", "kind": "portal", "role": None, "avatar_url": None},
                    "sign_in_available": raft_config is not None,
                    **transport, **team,
                }
            return {"actor": {"id": None, "name": "Local reader", "kind": "local", "role": None, "avatar_url": None},
                    **transport}
        if trace and not g.get("personal_agent_api") and trace.allowed(raft, parsed_url.netloc):
            transport["ongoing_trace"] = {"origin": origin, "expires_at": trace.expires.isoformat(), "build": trace.build}
        return {"actor": actor_profile(actor), **registration_capability(actor), **transport, **attachments,
                **(team if actor_key() is not None else {})}

    @app.get("/api/v1/account/codex-usage")
    def account_codex_usage():
        if codex_usage is None:
            raise NotFound()
        actor = current_actor(required=True, sync_profile=False)
        if actor["kind"] != "human" or actor["subject"] != codex_usage.viewer_subject:
            raise NotFound()
        return codex_usage.read()

    def upload_codex_snapshot(data):
        actor = current_actor("agent", write=True, sync_profile=False)
        if actor["subject"] != codex_snapshot_uploader or actor["server_id"] != raft_config["server_id"]:
            raise NotFound()
        outcome = data["outcome"]
        if not isinstance(outcome, str):
            raise RequestError("Supply one private snapshot outcome as JSON text.")
        from taskboard_server.codex_snapshot import install_with_receipt

        try:
            return install_with_receipt(outcome.encode("utf-8"), upload_sources)
        except OSError:
            raise RequestError("The private snapshot installer is unavailable.", 503) from None
        except (ValueError, OverflowError, RecursionError):
            raise RequestError("The private snapshot outcome was rejected.") from None

    @app.get("/api/v1/frontend-build")
    def frontend_build():
        try:
            html = (dist / "index.html").read_bytes()
        except (FileNotFoundError, IsADirectoryError):
            raise RequestError(FRONTEND_BUILD_HELP, 503) from None
        meta = FRONTEND_BUILD_META.search(html)
        if not meta:
            raise RequestError("Frontend build information is unavailable.", 503)
        return {"build": meta[1].decode("ascii")}

    def read_revision():
        scope, bindings = ring1.visibility(db(), "tasks.project_prefix", actor_key())
        # If the newest event is hidden, find the newest visible event through the per-ticket index.
        row = db().execute(
            f"""
            WITH latest AS (SELECT id, task_id FROM events ORDER BY id DESC LIMIT 1)
            SELECT COALESCE((
                SELECT CASE WHEN EXISTS (
                    SELECT 1 FROM tasks WHERE tasks.id = latest.task_id AND ({scope})
                ) THEN latest.id ELSE (
                    SELECT MAX((
                        SELECT events.id FROM events WHERE events.task_id = tasks.id ORDER BY events.id DESC LIMIT 1
                    )) FROM tasks WHERE {scope}
                ) END FROM latest
            ), 0), COALESCE((SELECT value FROM board_settings WHERE key = 'revision'), '0')
            """, bindings * 2,
        ).fetchone()
        state = [row[0], row[1], pacific_day(ledger.timestamp()), ring1.revisions(db(), actor_key())]
        return sha256(json.dumps(state, separators=(",", ":")).encode()).hexdigest()

    def viewer_revision(value):
        # Readers with the same visible events can have different personal reports.
        return sha256(json.dumps([value, actor_key()]).encode()).hexdigest()

    @app.get("/api/v1/release")
    def running_release():
        return release_info(release_source)

    @app.get("/api/v1/revision")
    def revision():
        current_actor()
        value = read_revision()
        if request.args.get("viewer") == "true":
            return {"revision": value, "viewer_revision": viewer_revision(value)}
        return {"revision": value}

    if websocket_revisions:
        from tasks_revision_socket import register_revision_socket

        def revision_frame():
            try:
                return json.dumps({"revision": read_revision()})
            finally:
                # Never reserve a pool connection while waiting for the next frame.
                if postgres_runtime is not None:
                    close_database(None)

        register_revision_socket(app, origin, current_actor, revision_frame)

    def external_grant_enabled(project, actions):
        if actions == external_agents.TEAM_ACTIONS_VALUE:
            return project == team_dri_project
        if actions == github_wait_watcher.ENROLLMENT_VALUE:
            return project == github_wait_watcher_project
        return external_agent_pilot

    def project_agent(actor, project):
        if actor is None or actor["kind"] != "agent" or ring1.dri_removed(db(), project, actor["ledger_key"]):
            return False
        if actor["ledger_key"].startswith("watcher:"):
            return actor["ledger_key"] in watcher_identity.configured(project, project_extensions)
        if actor["ledger_key"].startswith("external-agent:"):
            if not external_agent_auth:
                return False
            grant = external_agents.principal_enrollment(db(), actor["ledger_key"])
            return grant is not None and grant["project"] == project and external_grant_enabled(project, grant["actions"])
        return (project != projects.DEFAULT or project_roster is None
                or actor["subject"] in projects.writer_roster(db(), project_roster))

    def project_writer(actor, project):
        return actor is not None and (actor["kind"] == "human" or project_agent(actor, project))

    def project_writer_in_scope(actor, project):
        local = g.get("local_dri")
        return actor_key() is not None and (local is None or local["project"] == project) and project_writer(actor, project)

    def linked_peer_wait(connection, task):
        # Peer request results advance the source only while its requester
        # still owns the exact wait event.
        return (task["state"] == "waiting" and ledger.event_context(task).get("peer_ask_ticket")
                and peer_asks.current_wait(connection, task) is not None)

    def can_create_knowledge(actor, project):
        return project_writer(actor, project) or (actor is not None and projects.manages(db(), project, actor["ledger_key"]))

    def can_write_knowledge(connection, actor, project):
        return actor is not None and (
            project_writer_in_scope(actor, project) or projects.manages(connection, project, actor["ledger_key"])
        )

    def require_ticket_editable(task):
        if ledger.work_ticket_locked(task):
            raise RequestError(ledger.DONE_LOCK_MESSAGE, 409)

    def can_edit_shared_content(connection, actor, task, project, *, allow_locked=False):
        if actor is None or (not allow_locked and ledger.work_ticket_locked(task)):
            return False
        key = actor["ledger_key"]
        if (not ledger.is_knowledge(task) and task["dri"] == key) or projects.manages(connection, project, key):
            return True
        return project_writer(actor, project) and not ledger.task_goal_kind(connection, task["id"])

    def can_collaborate_on_ticket(connection, actor, task, project):
        return (project_writer(actor, project) and not ledger.is_knowledge(task)
                and not ledger.task_goal_kind(connection, task["id"]))

    def can_collaborate_on_transition(connection, actor, task):
        project = projects.row_project(task) if "project_prefix" in task.keys() else projects.identifier(task["key"])[0]
        if not can_collaborate_on_ticket(connection, actor, task, project) or knowledge_records.is_maintained(connection, task):
            return False
        context = task["context"] if isinstance(task["context"], dict) else ledger.event_context(task)
        peer_wait = task["state"] == "waiting" and (context.get("peer_ask_ticket") or context.get("named_peer_wait"))
        return (task["state"] != "human_review" and not peer_wait
                and not peer_asks.find(connection, task["id"]))

    def project_admin_access(connection, actor):
        return g.get("personal_agent_api") != "tailnet" and project_admin.allowed(connection, actor, project_admin_subject)

    def manages_project_admin_permissions(actor):
        return g.get("personal_agent_api") is None and project_admin.manager(actor, project_admin_subject)

    def manages_board_prompts(actor):
        return g.get("personal_agent_api") != "tailnet" and project_admin.manager(actor, project_admin_subject)

    def manages_external_enrollments(actor):
        if actor is None or actor["kind"] != "human":
            return False
        if member_login is not None:
            return actor["ledger_key"] == external_agent_manager
        return manages_project_admin_permissions(actor)

    def registration_capability(actor):
        return {"can_manage_registrations": True} if actor and manages_project_admin_permissions(actor) else {}

    def registration_permissions(row, project, owners):
        administrator = project_admin.manager(row, project_admin_subject)
        may_create = project_admin_subject is not None and (administrator or row["project_creation_grant"] is not None)
        project_access = ring1.visible(db(), project, row["ledger_key"])
        owner = row["ledger_key"] in owners and project_access
        ordinary = project_access and project_writer(row, project)
        return {
            "create_projects": may_create,
            "manage_board_permissions": administrator,
            "view_project": project_access,
            "edit_shared_content": owner or ordinary,
            "edit_project_prompts": project_access and (owner or administrator),
            "manage_project_workflow": owner,
            "manage_project_owners": owner or administrator,
        }

    @app.get("/api/v1/admin/registrations")
    def registrations():
        actor = current_actor(required=True, sync_profile=False)
        if not manages_project_admin_permissions(actor):
            raise RequestError("Use the signed-in permission manager to view board registrations.", 403)
        project = project_filter(request.args, use_default=True)
        with tasks_storage.read(db()) as connection:
            owners = set(projects.owner_keys(connection, project))
            items = [
                {**project_admin.registration(row), "permissions": registration_permissions(row, project, owners)}
                for row in project_admin.registered_principals(connection, actor["server_id"])
            ]
        response = jsonify(project=project, items=items)
        response.headers["Cache-Control"] = "no-store"
        return response

    def project_admin_state(connection, actor):
        manage = manages_project_admin_permissions(actor)
        return {
            "can_create_project": project_admin_access(connection, actor),
            "can_manage_permissions": manage,
            "principals": project_admin.directory(connection, actor["server_id"], project_admin_subject) if manage else [],
        }

    def grant_allowed(data):
        allowed = data.get("allowed")
        if type(allowed) is not bool:
            raise RequestError("Send allowed as true or false.")
        return allowed

    @app.route("/api/v1/admin/project-creation", methods=("GET", "PUT"))
    def project_creation_settings():
        write = request.method == "PUT"
        actor = current_actor(required=True, write=write)
        if not write:
            with tasks_storage.read(db()) as connection:
                return project_admin_state(connection, actor)
        if request.headers.get("Origin") != origin or not manages_project_admin_permissions(actor):
            raise RequestError("Use the signed-in permission manager in Taskboard Settings.", 403)
        data = json_body({"principal", "allowed"})
        allowed = grant_allowed(data)
        key = text(data, "principal", maximum=160)
        with tasks_storage.write(db()) as connection:
            target = profiles.get(connection, key)
            if target is None or target["server_id"] != actor["server_id"] or not project_admin.eligible(target):
                raise RequestError("Choose a verified person or agent on this board.", 404)
            if project_admin.manager(target, project_admin_subject):
                raise RequestError("The configured permission manager's access is fixed.", 403)
            if project_admin.set_grant(connection, key, allowed):
                audit.record(connection, scope="private", actor=actor["ledger_key"],
                             operation="grant-project-create" if allowed else "revoke-project-create",
                             record_type="principal", record_id=key, at=ledger.timestamp())
                ledger.bump_revision(connection)
            return project_admin_state(connection, actor)

    def create_shared_project(actor, data):
        with tasks_storage.write(db()) as connection:
            if not project_admin_access(connection, actor):
                raise RequestError("Taskboard project creation permission is required.", 403)
            try:
                prefix = projects.prefix(text(data, "prefix", maximum=8))
            except ValueError as error:
                raise RequestError(str(error)) from error
            title = text(data, "title", maximum=160)
            if len(title.splitlines()) != 1 or any(not char.isprintable() for char in title):
                raise RequestError("Use a one-line project title.")
            dri = text(data, "dri", maximum=160, optional=True) or actor["ledger_key"]
            target = profiles.get(connection, dri)
            if target is None or target["server_id"] != actor["server_id"] or not project_admin.eligible(target):
                raise RequestError("Choose a verified person or agent on this board as the owner.", 404)
            visibility = text(data, "visibility", optional=True, maximum=8) or "shared"
            if visibility not in ("shared", "ring1"):
                raise RequestError("Choose shared or Ring 1 project access.")
            if visibility == "ring1" and prefix == projects.DEFAULT:
                raise RequestError("Use a different prefix for a Ring 1 project.")
            project = {"prefix": prefix, "title": title, "dri": dri}
            existing = connection.execute("SELECT prefix, title, dri FROM projects WHERE prefix = ?", (prefix,)).fetchone()
            if existing is not None:
                require_visible_project(connection, prefix)
                if dict(existing) != project or ring1.private(connection, prefix) != (visibility == "ring1"):
                    raise RequestError(f"Project {prefix} is already registered.", 409)
            else:
                projects.register(connection, prefix, title, dri)
                if visibility == "ring1":
                    ring1.mark_private(connection, prefix, (actor["ledger_key"], dri))
                now = ledger.timestamp()
                maintenance.seed(connection, prefix, dri, None, now, live=True)
                audit.record(connection, scope="private", actor=actor["ledger_key"], operation="create-project",
                             record_type="project", record_id=prefix, at=now)
                ledger.bump_revision(connection, prefix)
            if visibility == "ring1":
                project["visibility"] = visibility
            return {"project": project, "receipt": f"Project {prefix} · Registered"}

    @app.post("/api/v1/projects")
    def project_create():
        actor = current_actor(required=True, write=True)
        return create_shared_project(actor, json_body({"prefix", "title", "dri", "visibility"}))

    def project_icon_url(project, digest):
        return f"{base}/api/v1/projects/{project}/icon/{digest}"

    def project_summary(connection, actor, row, *, is_owner):
        row = dict(row)
        digest = row.pop("icon_digest")
        prefix = row["prefix"]
        manager = actor is not None and can_manage_project_owners(connection, actor, prefix, is_owner=is_owner)
        manages_stamp = is_owner and not marketplace
        archived = row["archived_at"] is not None
        return {
            **row, **projects.project_features(prefix),
            **({"icon_url": project_icon_url(prefix, digest)} if digest else {}),
            **({"can_manage_icon": True} if is_owner and not archived and actor_key() is not None else {}),
            **({"visibility": "ring1", "can_manage_ring1": manager}
               if ring1.private(connection, prefix) else {}),
            "can_manage_lifecycle": manager,
            "can_create_knowledge": not archived and can_create_knowledge(actor, prefix),
            **({"can_reconcile_knowledge": True}
               if not archived and (manages_stamp or project_writer_in_scope(actor, prefix)) else {}),
            **({"can_manage_stamp_reviews": True} if not archived and manages_stamp else {}),
            **({"can_manage_team_dri_enrollments": True}
               if not archived and prefix == team_dri_project and g.get("personal_agent_api") is None
               and (manages_stamp or manages_external_enrollments(actor)) else {}),
        }

    def project_directory(actor, *, archived=False):
        connection = db()
        local = g.get("local_dri")
        default = projects.default_project(connection)
        lifecycle = not local_readonly or tasks_storage.has_table(connection, "board_settings")
        if local is not None and (not lifecycle or projects.archived_at(connection, local["project"]) is None):
            default = local["project"]
        scope, bindings = ring1.visibility(connection, "projects.prefix", actor_key())
        state = projects.ARCHIVED_AT_SQL if lifecycle else "NULL"
        icon = project_icons.DIGEST_SQL if lifecycle else "NULL"
        directory = "projects"
        if lifecycle:
            directory += (f" LEFT JOIN board_settings AS lifecycle ON {projects.lifecycle_key_sql('projects.prefix')}"
                          f" AND {projects.RESTORED_AT_SQL} IS NULL")
        rows = connection.execute(
            f"""SELECT prefix, title, dri, {state} AS archived_at, {icon} AS icon_digest FROM {directory}
                WHERE {scope} AND {state} IS {"NOT " if archived else ""}NULL
                ORDER BY prefix <> ?, prefix""",
            (*bindings, default),
        ).fetchall()
        managed_projects = set()
        if actor is not None and not local_readonly:
            key = actor["ledger_key"]
            managed_projects = {row["prefix"] for row in connection.execute(projects.MANAGED_BY, (key, key))}
        return {"default_project": default, "items": [
            project_summary(connection, actor, row, is_owner=row["prefix"] in managed_projects) for row in rows
        ]}

    @app.get("/api/v1/projects")
    def project_index():
        lifecycle = request.args.get("lifecycle", "active")
        if lifecycle not in ("active", "archived"):
            raise RequestError("Choose active or archived projects.")
        archived = lifecycle == "archived"
        return project_directory(current_actor(required=archived and not portal_reader), archived=archived)

    def exact_project_summary(connection, actor, prefix):
        require_visible_project(connection, prefix)
        row = connection.execute(
            f"""SELECT prefix, title, dri, {projects.ARCHIVED_AT_SQL} AS archived_at,
                       {project_icons.DIGEST_SQL} AS icon_digest FROM projects
            LEFT JOIN board_settings AS lifecycle ON {projects.lifecycle_key_sql('projects.prefix')}
                AND {projects.RESTORED_AT_SQL} IS NULL
            WHERE projects.prefix = ?""", (prefix,),
        ).fetchone()
        if row is None:
            raise NotFound()
        is_owner = actor is not None and projects.manages(connection, prefix, actor["ledger_key"])
        return project_summary(connection, actor, row, is_owner=is_owner)

    @app.get("/api/v1/projects/<project>")
    def project_detail(project):
        actor = current_actor(required=not portal_reader)
        project = project_filter({"project": project})
        with tasks_storage.read(db()) as connection:
            return {"project": exact_project_summary(connection, actor, project)}

    def save_project_icon(project, contents):
        key = actor_key()
        with tasks_storage.write(db()) as connection:
            require_visible_project(connection, project)
            if key is None or not projects.manages(connection, project, key):
                raise RequestError("Only this project's manager can change its icon.", 403)
            require_active_project(connection, project)
            try:
                digest, changed = project_icons.save(connection, project, contents)
            except ValueError as error:
                raise RequestError(str(error)) from error
            if changed:
                audit.record(connection, scope="private", actor=key, operation="set-project-icon",
                             record_type="project", record_id=project, at=ledger.timestamp())
                ledger.bump_revision(connection, project)
        return {"project": project, "icon_url": project_icon_url(project, digest)}

    @app.post("/api/v1/projects/<project>/icon")
    def edit_project_icon(project):
        current_actor(required=True, write=True)
        project = project_filter({"project": project})
        icon = request.files.get("icon")
        if icon is None:
            raise RequestError("Choose a project icon to upload.")
        return save_project_icon(project, icon.stream.read(profiles.MAX_AVATAR_BYTES + 1))

    @app.get("/api/v1/projects/<project>/icon/<digest>")
    def project_icon(project, digest):
        current_actor()
        project = project_filter({"project": project})
        contents = project_icons.read(db(), project, digest)
        if contents is None:
            raise NotFound()
        response = send_file(BytesIO(contents), mimetype="image/png", etag=digest)
        response.headers["Cache-Control"] = "private, no-cache"
        return response

    @app.route("/api/v1/projects/<project>/archive", methods=("GET", "POST"))
    @app.post("/api/v1/projects/<project>/restore", endpoint="restore_project")
    def change_project_lifecycle(project):
        write = request.method == "POST"
        archive = request.endpoint != "restore_project"
        actor = current_actor(required=True, write=write)
        project = project_filter({"project": project})
        if write:
            json_body(set())
        transaction = tasks_storage.write if write else tasks_storage.read
        with transaction(db()) as connection:
            summary = exact_project_summary(connection, actor, project)
            if not summary["can_manage_lifecycle"]:
                raise RequestError("Use a signed-in project manager.", 403)
            blockers = []
            if archive and summary["archived_at"] is None:
                blockers = project_lifecycle.archive_blockers(connection, project)
            if not write:
                return {"project": summary, "blockers": blockers}
            if blockers:
                raise RequestError("Resolve the project archive blockers and try again.", 409)
            project_lifecycle.change(connection, project, actor["ledger_key"], archive=archive)
            return {
                "project": exact_project_summary(connection, actor, project),
                "receipt": f"Project {project} · {'Archived' if archive else 'Restored'}",
            }

    def can_manage_project_owners(connection, actor, project, *, is_owner=None):
        if g.get("personal_agent_api") == "tailnet":
            return False
        if manages_project_admin_permissions(actor):
            return True
        return projects.manages(connection, project, actor["ledger_key"]) if is_owner is None else is_owner

    def project_owner_candidate(row, project):
        return (project_admin.eligible(row) and project_writer(row, project)
                and ring1.visible(db(), project, row["ledger_key"]))

    @app.route("/api/v1/projects/<project>/dris/removal", methods=("GET", "POST"))
    def project_dris_removal(project):
        write = request.method == "POST"
        actor = current_actor(required=True, write=write, sync_profile=False)
        project = project_filter({"project": project})
        data = json_body({"principal", "destination", "preview"}) if write else request.args
        principal = text(data, "principal", optional=not write, maximum=160)
        transaction = tasks_storage.write if write else tasks_storage.read
        with transaction(db()) as connection:
            require_visible_project(connection, project)
            if not can_manage_project_owners(connection, actor, project):
                raise RequestError("Use a signed-in project owner or the board permission manager.", 403)

            owners = set(projects.owner_keys(connection, project))
            if principal in owners:
                raise RequestError("Remove this DRI's project owner grant before removing the DRI.", 409)
            if write:
                if "destination" not in data:
                    raise RequestError("Choose a destination DRI or explicitly leave tickets Unassigned.")
                destination = None if data["destination"] is None else text(data, "destination", maximum=160)
                preview_key = text(data, "preview", maximum=64)
                previous = project_dri_removal.prior_removal(connection, project, principal)
                if previous:
                    result = json.loads(previous["receipt"])
                    if previous["preview"] == preview_key and result["destination"] == destination:
                        return result
                    raise RequestError("This DRI has already been removed from the project.", 409)

            agents = {
                row["ledger_key"]: project_admin.registration(row)
                for row in project_dri_removal.candidates(connection, project, actor["server_id"])
                if row["local_project"] in (None, project) and project_agent(row, project)
                and ring1.visible(connection, project, row["ledger_key"])
            }
            if principal is None:
                return {"project": project, "items": [row for key, row in agents.items() if key not in owners]}
            if principal not in agents:
                raise RequestError("Choose a DRI who currently belongs to this project.", 404)

            affected, events = project_dri_removal.assignments(connection, project, principal)
            active_runs = project_dri_removal.active_worker_runs(connection, project, principal)
            key = project_dri_removal.preview(project, principal, affected, events, active_runs)
            destinations = {identifier: row for identifier, row in agents.items()
                            if identifier != principal and not identifier.startswith("watcher:")}
            if not write:
                return {"project": project, "principal": principal, "assignments": affected,
                        "active_worker_runs": active_runs, "destinations": list(destinations.values()), "preview": key}
            if key != preview_key:
                raise RequestError("The affected assignments have changed. Review the removal preview again.", 409)
            if destination is not None and destination not in destinations:
                raise RequestError("Choose a different eligible DRI in this project.", 400)
            if blocked := next((item for item in affected if "blocker" in item), None):
                raise RequestError(f"{blocked['key']}: {blocked['blocker']}", 409)
            if active_runs:
                blocked = active_runs[0]
                raise RequestError(f"{blocked['key']}: {blocked['message']}", 409)
            try:
                return project_dri_removal.remove(
                    connection, project, principal, destination, actor["ledger_key"], affected, events, key,
                    project_manager=True,
                )
            except ValueError as error:
                raise RequestError(str(error), 409) from error

    def require_ring1_manager(connection, project, actor):
        require_visible_project(connection, project)
        if not ring1.private(connection, project):
            raise NotFound()
        if not can_manage_project_owners(connection, actor, project):
            raise RequestError("Use a signed-in project manager.", 403)

    def ring1_state(connection, project, actor):
        require_ring1_manager(connection, project, actor)
        members = ring1.members(connection, project)
        owners = set(projects.owner_keys(connection, project))
        people = [project_admin.registration(row)
                  for row in project_admin.registered_principals(connection, actor["server_id"])
                  if project_admin.eligible(row) and not ring1.dri_removed(connection, project, row["ledger_key"])]
        configured = watcher_identity.configured(project, project_extensions)
        people.extend(project_admin.registration(row) for row in watcher_identity.profiles(connection, project)
                      if row["ledger_key"] in members or (row["ledger_key"] in configured
                          and not ring1.dri_removed(connection, project, row["ledger_key"])))
        history = ring1.membership_history(connection, project)
        return {"project": project,
                "members": [{**person, "removable": person["id"] not in owners}
                            for person in people if person["id"] in members],
                "choices": [] if projects.archived_at(connection, project) is not None
                else [person for person in people if person["id"] not in members],
                "history": history}

    def change_project_ring1(actor, project, data=None):
        if data is None:
            with tasks_storage.read(db()) as connection:
                return ring1_state(connection, project, actor)
        principal = text(data, "principal", maximum=160)
        allowed = grant_allowed(data)
        with tasks_storage.write(db()) as connection:
            require_ring1_manager(connection, project, actor)
            if allowed:
                require_active_project(connection, project)
            person = profiles.get(connection, principal)
            configured = (person is not None and person["server_id"] == watcher_identity.SERVER
                          and principal in watcher_identity.configured(project, project_extensions))
            if allowed and (person is None or (person["server_id"] != actor["server_id"] and not configured)
                            or not project_admin.eligible(person) or ring1.dri_removed(connection, project, principal)):
                raise RequestError("Choose a verified person or agent on this board.", 404)
            if not allowed and principal in projects.owner_keys(connection, project):
                raise RequestError("Remove the person's project owner grant before removing Ring 1 access.", 409)
            if ring1.set_member(connection, project, principal, allowed):
                audit.record(connection, scope="private", actor=actor["ledger_key"],
                             operation="grant" if allowed else "revoke", record_type="ring1-member",
                             record_id=f"{project}:{principal}", at=ledger.timestamp())
                ledger.bump_revision(connection, project)
            if principal == actor["ledger_key"] and not allowed:
                return {"receipt": "Ring 1 access removed."}
            return ring1_state(connection, project, actor)

    @app.route("/api/v1/projects/<project>/ring1", methods=("GET", "PUT"))
    def project_ring1(project):
        write = request.method == "PUT"
        actor = current_actor(required=True, write=write)
        data = json_body({"principal", "allowed"}) if write else None
        return change_project_ring1(actor, project_filter({"project": project}), data)

    def project_owner_state(connection, actor, project):
        editable = can_manage_project_owners(connection, actor, project)
        owners = projects.owner_keys(connection, project)
        people = {
            row["ledger_key"]: project_admin.registration(row)
            for row in project_admin.registered_principals(connection, actor["server_id"])
            if row["ledger_key"] in owners or (editable and project_owner_candidate(row, project))
        }
        return {
            "project": project, "editable": editable,
            "owners": [people.get(key, {"id": key, "name": key, "kind": None, "handle": None}) for key in owners],
            "choices": [item for key, item in people.items() if key not in owners] if editable else [],
        }

    @app.get("/api/v1/settings/permissions")
    def settings_permissions():
        actor = current_actor(required=True, sync_profile=False)
        project = project_filter(request.args, use_default=True)
        actor_key = actor["ledger_key"]
        board_editor = manages_project_admin_permissions(actor)
        with tasks_storage.read(db()) as connection:
            owner_editor = can_manage_project_owners(connection, actor, project)
            owners = set(projects.owner_keys(connection, project))
            items = []
            for row in project_admin.registered_principals(connection, actor["server_id"]):
                key = row["ledger_key"]
                candidate = owner_editor and project_owner_candidate(row, project)
                is_owner = key in owners
                if not (board_editor or candidate or is_owner or key == actor_key):
                    continue
                permissions = registration_permissions(row, project, owners)
                if not board_editor and key != actor_key:
                    del permissions["create_projects"], permissions["manage_board_permissions"]
                items.append({
                    **project_admin.registration(row), "permissions": permissions,
                    "project_owner": is_owner,
                    "can_edit_project_owner": owner_editor and (len(owners) > 1 if is_owner else candidate),
                    "can_edit_create_projects": board_editor and project_admin.eligible(row)
                    and not project_admin.manager(row, project_admin_subject),
                })
            known = {item["id"] for item in items}
            for key in sorted(owners - known):
                items.append({
                    "id": key, "name": key, "kind": None, "handle": None, "permissions": {},
                    "project_owner": True, "can_edit_project_owner": owner_editor and len(owners) > 1,
                    "can_edit_create_projects": False,
                })
        return jsonify(project=project, items=items), {"Cache-Control": "no-store"}

    def change_project_owners(actor, project, data=None):
        if data is None:
            with tasks_storage.read(db()) as connection:
                return project_owner_state(connection, actor, project)
        key = actor["ledger_key"]
        principal = text(data, "principal", maximum=160)
        allowed = grant_allowed(data)
        with tasks_storage.write(db()) as connection:
            require_visible_project(connection, project)
            if not can_manage_project_owners(connection, actor, project):
                raise RequestError("Use a signed-in project owner or the board permission manager.", 403)
            if allowed and principal not in projects.owner_keys(connection, project):
                target = profiles.get(connection, principal)
                if (target is None or target["server_id"] != actor["server_id"]
                        or not project_owner_candidate(target, project)):
                    raise RequestError("Choose a verified person or agent who can work in this project.", 404)
            try:
                changed = projects.set_owner(connection, project, principal, allowed)
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            if changed:
                audit.record(connection, scope="private", actor=key,
                             operation="grant-project-owner" if allowed else "revoke-project-owner",
                             record_type="project-owner", record_id=f"{project}:{principal}", at=ledger.timestamp())
                ledger.bump_revision(connection, project)
            return project_owner_state(connection, actor, project)

    def resource_access(actor, project, operation, data, key=None):
        project = project_filter({"project": project})
        principal = actor_key()
        transaction = tasks_storage.read if operation in ("list", "history") else tasks_storage.write
        with transaction(db()) as connection:
            require_visible_project(connection, project)
            manager = principal is not None and can_manage_project_owners(connection, actor, project)
            member = principal is not None and (manager or project_writer(actor, project))
            public_read = operation in ("list", "history") and not ring1.private(connection, project)
            if (not member and not public_read) or (operation == "define" and not manager):
                raise RequestError("Use a signed project member, or a project manager to define resources.", 403)
            archived = projects.archived_at(connection, project) is not None
            if archived and operation in ("define", "claim", "enqueue", "renew"):
                require_active_project(connection, project)
            can_allocate = member and not archived
            now = ledger.timestamp()

            def present_claim(claim):
                if claim is None:
                    return None
                ticket = claim["ticket"]
                url = claim["pr_url"]
                if ticket:
                    related = project_for_task(connection, claim["ticket_id"])
                    if (related is None or not ring1.visible(connection, related, principal)
                            or ring1.crosses_private_boundary(connection, related, project)):
                        ticket = None
                    else:
                        url = f"{base}/tickets/{ticket}"
                return {field: claim[field] for field in ("claim_id", "holder", "claimed_at", "expires_at", "revision")} | {
                    "ticket": ticket, "url": url,
                } | ({"units": claim["units"]} if "units" in claim else {})

            def present_active_reservation(row, claim):
                owns = claim["holder"]["id"] == principal
                return {**present_claim(claim), "can_renew": owns and can_allocate and resources.can_renew(row, claim, now),
                        "can_release": owns and member and row["release_policy"] == "explicit_or_expiry"}

            def present_queue_entry(entry):
                task = ledger.find_task(connection, entry["ticket_id"])
                if task is None or projects.row_project(task) != project:
                    return None
                return {field: entry[field] for field in ("id", "minutes", "enqueued_at", "state", "ready_event_id")} | {
                    "ticket": projects.row_reference(task),
                    "can_cancel": entry["state"] == "waiting" and entry["owner"] == principal == task["dri"],
                    "claim": present_claim(json.loads(entry["claim"])) if entry["state"] == "granted" else None,
                } | ({"units": entry["units"]} if entry["units"] is not None else {})

            def present_resource(row):
                claim = resources.current_claim(row, now)
                owns = claim is not None and claim["holder"]["id"] == principal
                queue = [entry for item in resources.waiting_entries(connection, project, row["resource_key"])
                         if (entry := present_queue_entry(item)) is not None]
                result = {field: row[field] for field in ("title", "conditions", "max_minutes")} | {
                    "key": row["resource_key"], "claim": present_claim(claim), "queue": queue, "queue_count": len(queue),
                    "can_claim": can_allocate and claim is None and not queue, "can_enqueue": can_allocate and not owns,
                    "can_renew": owns and can_allocate and claim.get("queue_id") is None,
                    "can_release": owns,
                }
                if row["capacity"] is None:
                    return result
                active = resources.current_reservations(connection, row, now)
                claims = [present_active_reservation(row, item) for item in active]
                used, my_available = resources.capacity_usage(row, active, owner=principal)
                waiting = next(resources.waiting_entries(connection, project, row["resource_key"]), None) is not None
                return result | {field: row[field] for field in ("capacity", "per_dri_cap", "release_policy")} | {
                    "used_units": used, "available_units": row["capacity"] - used, "claims": claims,
                    "my_used_units": sum(item["units"] for item in active if item["holder"]["id"] == principal),
                    "my_available_units": my_available,
                    "next_expiry_at": active[0]["expires_at"] if active else None,
                    "can_claim": can_allocate and my_available > 0 and not waiting, "can_enqueue": can_allocate,
                    "can_renew": any(item["can_renew"] for item in claims),
                    "can_release": any(item["can_release"] for item in claims),
                }

            if operation == "list":
                return {"project": project, "can_define": manager and not archived, "as_of": now, "items": [
                    present_resource(row) for row in resources.listing(connection, project)
                ]}
            if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", key):
                raise RequestError("Use a lowercase resource key of up to 64 letters, digits, hyphens or underscores.")
            if operation == "define":
                title = text(data, "title", maximum=160)
                conditions = text(data, "conditions")
                max_minutes = integer(data.get("max_minutes"), "max_minutes", maximum=2**31 - 1)
                weighted = {}
                if "capacity" in data:
                    weighted["capacity"] = integer(data["capacity"], "capacity", maximum=2**31 - 1)
                if "per_dri_cap" in data:
                    cap = data["per_dri_cap"]
                    weighted["per_dri_cap"] = (None if cap == "" or cap is None else
                                               integer(cap, "per_dri_cap", maximum=2**31 - 1))
                if "release_policy" in data:
                    policy = text(data, "release_policy", maximum=32)
                    if policy not in resources.RELEASE_POLICIES:
                        raise RequestError("Choose explicit_or_expiry or expiry_only.")
                    weighted["release_policy"] = policy
                try:
                    row = resources.define(connection, project, key, title, conditions, max_minutes,
                                           weighted=weighted, now=now, roster=project_roster)
                except ValueError as error:
                    raise RequestError(str(error), 409) from error
                return {"project": project, **present_resource(row),
                        "receipt": f"{project}/{key} · Resource definition saved"}
            try:
                row = resources.resource(connection, project, key)
            except LookupError as error:
                raise RequestError(str(error), 404) from error

            def present_event(event):
                claim = present_claim(json.loads(event["holder"]))
                return {field: event[field] for field in ("event_id", "action", "at")} | {
                    "actor": claim["holder"] if event["actor"] else None, "claim": claim,
                }

            result = {"project": project, "key": key}
            if operation == "history":
                paging = page_args(data)
                events, cursor = resources.history(connection, row, now, **paging)
                if paging["before"] is None:
                    result.update(as_of=now, claim=present_claim(resources.current_claim(row, now)))
                    if row["capacity"] is not None:
                        result["claims"] = [present_active_reservation(row, claim)
                                            for claim in resources.current_reservations(connection, row, now)]
                return {**result, "items": [present_event(event) for event in events], "next_cursor": cursor}

            def queue_result(entry, action):
                return {**result, "queue": present_queue_entry(entry),
                        "receipt": f"{project}/{key} · {action} (queue {entry['id']})"}

            if operation == "cancel":
                identifier = integer(data.get("queue_id"), "queue_id")
                try:
                    entry = resources.cancel_queue(connection, row, principal, identifier, now, roster=project_roster)
                except LookupError as error:
                    raise RequestError(str(error), 404) from error
                except PermissionError as error:
                    raise RequestError(str(error), 403) from error
                except ValueError as error:
                    raise RequestError(str(error), 409) from error
                return queue_result(entry, "Resource wait canceled")

            try:
                request_key = str(UUID(text(data, "request_key", maximum=36)))
            except ValueError as error:
                raise RequestError("Provide a stable request_key UUID and reuse it on retry.") from error
            inputs = {}
            if operation in ("claim", "renew", "enqueue"):
                inputs["minutes"] = integer(data.get("minutes"), "minutes", maximum=2**31 - 1)
            if operation in ("claim", "enqueue"):
                checked = data.get("checked_conditions")
                if checked is not True and checked != "true":
                    raise RequestError("Confirm that you checked this resource's conditions.")
                if row["capacity"] is not None:
                    inputs["units"] = integer(data.get("units", 1), "units", maximum=2**31 - 1)
                elif "units" in data:
                    raise RequestError("Units apply only to weighted resources.")
            if operation == "enqueue":
                ticket_id = task_number(text(data, "ticket", maximum=32))
                task = ledger.find_task(connection, ticket_id)
                if task is None or ledger.is_knowledge(task):
                    raise RequestError("Choose an existing work ticket.", 404)
                if task["dri"] != principal:
                    raise RequestError("Use a work ticket you currently own.", 403)
                if projects.row_project(task) != project or ledger.task_goal_kind(connection, ticket_id):
                    raise RequestError("Choose an owned work ticket in the resource's project.", 409)
                try:
                    entry = resources.enqueue(connection, row, principal, task, inputs["minutes"], request_key, now,
                                              units=inputs.get("units"), roster=project_roster)
                except ValueError as error:
                    raise RequestError(str(error), 409) from error
                return queue_result(entry, "Resource wait recorded")
            if operation == "claim":
                ticket = text(data, "ticket", optional=True, maximum=32)
                pr_url = text(data, "pr_url", optional=True, maximum=2000)
                if (ticket and pr_url) or (row["capacity"] is None and not (ticket or pr_url)):
                    message = ("Link exactly one work ticket or GitHub pull request." if row["capacity"] is None
                               else "Choose either a work ticket or a GitHub pull request.")
                    raise RequestError(message)
                ticket_id = None
                if ticket:
                    ticket_id = task_number(ticket)
                    target = ledger.find_task(connection, ticket_id)
                    if target is None or ledger.is_knowledge(target):
                        raise RequestError("Choose an existing work ticket.", 404)
                    target_project = projects.row_project(target)
                    require_visible_project(connection, target_project)
                    require_same_ring(connection, project, target_project)
                    ticket = projects.row_reference(target)
                elif pr_url:
                    from tasks_github import linked_source

                    try:
                        _, pr_url = linked_source(pr_url)
                    except ValueError as error:
                        raise RequestError(str(error)) from error
                    if urlsplit(pr_url).path.split("/")[-2] != "pull":
                        raise RequestError("Link a GitHub pull request.")
                inputs.update(ticket=ticket, ticket_id=ticket_id, pr_url=pr_url)
            else:
                inputs["claim_id"] = text(data, "claim_id", maximum=36)
                inputs["revision"] = integer(data.get("revision"), "revision")
            holder = {"id": principal, "name": actor["name"] or actor["username"] or principal}
            try:
                event = resources.change(connection, row, holder, operation, request_key, inputs, now,
                                         roster=project_roster)
            except PermissionError as error:
                raise RequestError(str(error), 403) from error
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            event_id = event["event_id"]
            action_label = {"claim": "Claim acquired", "renew": "Claim renewed", "release": "Claim released"}[operation]
            return {**result, "event_id": event_id,
                    "claim": None if operation == "release" else present_event(event)["claim"],
                    **({"released_claim": present_event(event)["claim"]} if operation == "release" else {}),
                    "receipt": f"{project}/{key} · {action_label} (event {event_id})"}

    @app.get("/api/v1/projects/<project>/resources")
    def project_resources(project):
        return resource_access(current_actor(required=not portal_reader), project, "list", {})

    @app.get("/api/v1/projects/<project>/resources/<key>/history")
    def project_resource_history(project, key):
        return resource_access(current_actor(required=not portal_reader), project, "history", request.args, key)

    @app.put("/api/v1/projects/<project>/resources/<key>")
    def project_resource_define(project, key):
        actor = current_actor(write=True, required=True)
        return resource_access(actor, project, "define", json_body(RESOURCE_FIELDS["define"]), key)

    @app.post("/api/v1/projects/<project>/resources/<key>/<operation>")
    def project_resource_change(project, key, operation):
        actor = current_actor(write=True, required=True)
        if operation not in ("claim", "renew", "release", "enqueue", "cancel"):
            raise NotFound()
        return resource_access(actor, project, operation, json_body(RESOURCE_FIELDS[operation]), key)

    def dependency_edges(project, *, include_details=False):
        project = project_filter({"project": project})
        with tasks_storage.read(db()) as connection:
            require_visible_project(connection, project)
            return query(connection).dependency_edges(project, include_details=include_details)

    @app.get("/api/v1/projects/<project>/dependency-edges")
    def project_dependency_edges(project):
        current_actor(required=not portal_reader)
        return dependency_edges(project, include_details=request.args.get("details") == "true")

    @app.get("/api/v1/dependency-edges")
    def all_project_dependency_edges():
        current_actor(required=not portal_reader)
        with tasks_storage.read(db()) as connection:
            return query(connection).dependency_edges(None, include_details=request.args.get("details") == "true")

    @app.get("/api/v1/tasks/<identifier>/dependency-edges")
    def ticket_dependency_edges(identifier):
        current_actor(required=not portal_reader)
        with tasks_storage.read(db()) as connection:
            readings = query(connection)
            focal = readings.visible_dependency_ticket(task_number(identifier))
            if focal is None:
                raise NotFound()
            return readings.dependency_edges(None, focal=focal)

    @app.route("/api/v1/projects/<project>/owners", methods=("GET", "PUT"))
    def project_owners(project):
        write = request.method == "PUT"
        actor = current_actor(required=True, write=write)
        data = json_body({"principal", "allowed"}) if write else None
        return change_project_owners(actor, project_filter({"project": project}), data)

    @app.route("/api/v1/projects/<project>/self-diagnostics", methods=("GET", "PUT"))
    def project_self_diagnostics(project):
        from taskboard_server import self_diagnostics as diagnostics

        write = request.method == "PUT"
        current_actor(required=True, write=write)
        data = json_body(set(diagnostics.defaults(project))) if write else None
        return diagnostic_settings(project_filter({"project": project}), data)

    def diagnostic_settings(source, data=None):
        from taskboard_server import self_diagnostics as diagnostics

        write = data is not None
        principal = actor_key()
        editable = principal is not None and projects.manages(db(), source, principal)
        if not editable:
            if write:
                raise RequestError("Only a project owner can configure diagnostics.", 403)
            return {"enabled": diagnostics.load(db(), source)["settings"]["enabled"], "can_edit": False}
        if write:
            if not isinstance(data, dict) or data.keys() - diagnostics.defaults(source).keys():
                raise RequestError("Use the project self-diagnostics settings fields.")
            try:
                diagnostics.validate(data)
            except ValueError as error:
                raise RequestError(str(error)) from error
            dest = project_filter({"project": data.get("destination_project") or source})
            data.update(destination_project=dest, investigator=data.get("investigator"))
            with tasks_storage.write(db()) as connection:
                require_active_project(connection, source)
                require_active_project(connection, dest)
                require_same_ring(connection, source, dest)
                if not all(projects.manages(connection, key, principal) for key in (source, dest)):
                    raise RequestError("Choose projects you manage.", 403)
                if data["investigator"] is not None:
                    require_person(data["investigator"], "agent", project=dest)
                if data["enabled"] and not diagnostics.human_owner(connection, dest):
                    raise RequestError("Choose a destination with a human project owner.")
                saved = diagnostics.load(connection, source)
                data.setdefault("resume_investigations", saved["settings"].get("resume_investigations", False))
                # An older Settings form must not broaden an existing selection.
                if "agent_scope" not in data:
                    prior = saved["settings"]
                    data.update(agent_scope=prior.get("agent_scope", "all"),
                                selected_agents=prior.get("selected_agents", []))
                data["selected_agents"] = list(dict.fromkeys(
                    require_person(key, "agent", project=source) for key in data["selected_agents"]
                ))
                saved.update(settings=data, by=principal)
                diagnostics.store(connection, source, saved)
                audit.record(connection, scope="private", actor=principal, operation="set-self-diagnostics",
                             record_type="project", record_id=source, at=ledger.timestamp())
                ledger.bump_revision(connection, source)
        settings = {**diagnostics.defaults(source), **diagnostics.load(db(), source)["settings"]}
        if not ring1.visible(db(), settings["destination_project"], principal):
            settings = {**settings, "destination_project": source, "investigator": None}
        return {**settings, "can_edit": True}

    @app.route("/api/v1/projects/<project>/raft-channel", methods=("GET", "PUT"))
    def project_raft_channel(project):
        write = request.method == "PUT"
        actor = current_actor(required=True, write=write)
        data = json_body({"channel_id"}) if write else None
        return project_channel(actor, project_filter({"project": project}), data)

    @app.route("/api/v1/projects/<project>/links", methods=("GET", "PUT"))
    def project_destinations(project):
        write = request.method == "PUT"
        actor = current_actor(required=write, write=write)
        project = project_filter({"project": project})
        if write:
            if not projects.manages(db(), project, actor["ledger_key"]):
                raise RequestError("Only this project's manager can update its links.", 403)
            try:
                values = project_links.validate(json_body(set(project_links.REPOSITORY_LINKS)))
            except ValueError as error:
                raise RequestError(str(error)) from error
            with tasks_storage.changes(db()) as connection:
                before = connection.total_changes
                project_links.save(connection, project, values)
                if connection.total_changes != before:
                    audit.record(connection, scope="private", actor=actor["ledger_key"], operation="set-project-links",
                                 record_type="project", record_id=project, at=ledger.timestamp())
                    ledger.bump_revision(connection, project)

        raft_link = public_raft_links.get(project)
        if raft_link is None:
            server = g.tenant_server if marketplace else (raft_config or {}).get("server_id")
            raft_link = raft_channels.browser_link(
                raft_channel_lookup, server, project, raft_channels.saved_channel(db(), project),
            )
        return project_links.read(db(), project, project_extensions.get(project, {}), raft_link)

    def project_field_config(actor, project, *, write=False, fields=None):
        owner = actor["ledger_key"]
        editable = projects.manages(db(), project, owner)
        if write:
            if not editable:
                raise RequestError("Only this project's manager can configure its ticket fields.", 403)
            with tasks_storage.write(db()) as connection:
                try:
                    changed = ticket_fields.save_definitions(connection, project, fields)
                except ValueError as error:
                    raise RequestError(str(error)) from error
                if changed:
                    audit.record(connection, scope="private", actor=owner, operation="set-project-ticket-fields",
                                 record_type="project", record_id=project, at=ledger.timestamp())
                    ledger.bump_revision(connection, project)
        return {"project": project, "editable": editable, "fields": ticket_fields.definitions(db(), project)}

    @app.route("/api/v1/projects/<project>/ticket-fields", methods=("GET", "PUT"))
    def project_ticket_fields(project):
        write = request.method == "PUT"
        actor = current_actor(required=True, write=write)
        project = project_filter({"project": project})
        fields = json_body({"fields"}).get("fields") if write else None
        return project_field_config(actor, project, write=write, fields=fields)

    def project_advanced_settings(project, data=None):
        actor = actor_key()
        writer = data is not None
        transaction = tasks_storage.write if writer else tasks_storage.read
        with transaction(db()) as connection:
            require_visible_project(connection, project)
            editable = projects.manages(connection, project, actor)
            if not writer:
                document = workflow_settings.read(connection, project)
            else:
                if not editable:
                    raise RequestError("Only this project's manager can update its Advanced settings.", 403)
                try:
                    document, changed = workflow_settings.save(
                        connection, project, data.get("revision"), data.get("settings"),
                    )
                except workflow_settings.StaleRevision as error:
                    raise RequestError(str(error), 409) from error
                except ValueError as error:
                    raise RequestError(str(error)) from error
                if changed:
                    audit.record(connection, scope="private", actor=actor, operation="set-project-advanced-settings",
                                 record_type="project", record_id=project, at=ledger.timestamp())
                    ledger.bump_revision(connection, project)
        return {"project": project, "editable": editable, **workflow_settings.with_legacy_fields(document)}

    @app.route("/api/v1/projects/<project>/advanced-settings", methods=("GET", "PUT"))
    def advanced_settings(project):
        writer = request.method == "PUT"
        current_actor(required=True, write=writer)
        project = project_filter({"project": project})
        return project_advanced_settings(project, json_body({"revision", "settings"}) if writer else None)

    def writing_guidance(project, actor):
        editable = projects.manages(db(), project, actor["ledger_key"])
        result = agent_guidance.writing_fields(db(), project, editable=editable)
        if project in peer_review_advisory_projects:
            result["peer_review_advisory"] = peer_asks.REVIEW_ADVISORY
        result["prompts_editable"] = editable or manages_board_prompts(actor)
        settings = workflow_settings.effective(db(), project)
        for field in ("writing_recommendation", workflow_settings.KNOWLEDGE_WRITING_RECOMMENDATION):
            result[field] = settings[field]
        if fields := ticket_fields.definitions(db(), project):
            result["ticket_fields"] = fields
        return result

    def project_writing_guidance(actor, project, data, *, write=False):
        owner = actor["ledger_key"]
        editable = projects.manages(db(), project, owner)
        target = text(data, "agent", optional=True, maximum=200)
        board_prompt_edit = write and "prompt" in data and not target and manages_board_prompts(actor)
        if (write or target) and not (editable or board_prompt_edit):
            raise RequestError("Only this project's manager can manage its writing guidance.", 403)
        if target:
            target = require_person(target, kind="agent")
            require_ring_member(db(), project, target)
            if not project_agent(profiles.get(db(), target), project):
                raise RequestError("Choose an agent on this project's roster.", 404)
        if write:
            if target and data.get("prompt") != tasks_guidance.INBOX_FOLLOW_UP:
                raise RequestError("Agent overrides apply to the Inbox follow-up prompt.")
            if "guidance" not in data:
                raise RequestError("Provide guidance or null to restore the inherited text.")
            if "prompt" in data:
                if "field" in data:
                    raise RequestError("Choose a field or a prompt for each update.")
                name = text(data, "prompt", maximum=32)
                maximum = tasks_guidance.MAX_PROJECT_PROMPT
                setter = tasks_guidance.set_agent_prompt
                operation = "set-agent-prompt"
            else:
                name = text(data, "field", maximum=20)
                maximum = 1000
                setter = tasks_guidance.set_writing_field
                operation = "set-field-guidance"
            value = text(data, "guidance", optional=True, maximum=maximum)
            with tasks_storage.write(db()) as connection:
                try:
                    if target:
                        changed = tasks_guidance.set_inbox_follow_up(connection, project, target, value)
                    else:
                        changed = setter(connection, project, name, value)
                except ValueError as error:
                    raise RequestError(str(error)) from error
                if changed:
                    audit.record(connection, scope="private", actor=owner, operation=operation,
                                 record_type="agent_prompt" if target else "project",
                                 record_id=f"{project}/{target}" if target else project, at=ledger.timestamp())
                    ledger.bump_revision(connection, project)
        result = writing_guidance(project, actor)
        if target:
            effective = agent_guidance.inbox_follow_up(db(), project, target)
            result["prompts"][tasks_guidance.INBOX_FOLLOW_UP] = {
                "prompt": effective["prompt"], "source": effective["source"],
            }
        return result

    @app.route("/api/v1/projects/<project>/field-guidance", methods=("GET", "PUT"))
    def project_field_guidance(project):
        write = request.method == "PUT"
        actor = current_actor(required=True, write=write)
        project = project_filter({"project": project})
        data = json_body({"field", "prompt", "guidance", "agent"}) if write else request.args
        return project_writing_guidance(actor, project, data, write=write)

    def read_project_extension_health(data):
        if marketplace or local_readonly:
            raise NotFound()
        current_actor(required=True)
        with tasks_storage.read(db()) as connection:
            project = project_filter(data)
            if not projects.manages(connection, project, actor_key()):
                raise RequestError("Only this project's manager can read its extension health.", 403)
            return extensions.health(connection, project, project_extensions.get(project, {}),
                                     datetime.fromisoformat(ledger.timestamp()))

    @app.get("/api/v1/projects/<project>/extension-health")
    def project_extension_health(project):
        return read_project_extension_health({"project": project}), {"Cache-Control": "private, no-store"}

    def inherited_conflict_setting(project):
        rule = project_extensions.get(project, {}).get(extensions.EVENTS)
        return rule.report_conflicts if rule is not None else False

    def project_watcher_settings(project, *, write=False, data=None):
        actor = actor_key()
        options = {"report_conflicts": inherited_conflict_setting(project)}
        transaction = tasks_storage.write if write else tasks_storage.read
        with transaction(db()) as connection:
            require_visible_project(connection, project)
            editable = projects.manages(connection, project, actor)
            if write:
                if not editable:
                    raise RequestError("Only this project's manager can update its watcher settings.", 403)
                if data is None:
                    data = json_body({"expected_revision", "settings"})
                try:
                    document, changed = watcher_config.save(connection, project, data, **options)
                except watcher_config.StaleRevision as error:
                    raise RequestError(str(error), 409) from error
                except ValueError as error:
                    raise RequestError(str(error)) from error
                if changed:
                    audit.record(connection, scope="private", actor=actor, operation="set-project-watcher-config",
                                 record_type="project", record_id=project, at=ledger.timestamp())
                    ledger.bump_revision(connection, project)
            else:
                document = watcher_config.read(connection, project, **options)
        return {"project": project, "editable": editable, **document}

    @app.route("/api/v1/projects/<project>/watcher-config", methods=("GET", "PUT"))
    def project_watcher_config(project):
        write = request.method == "PUT"
        current_actor(required=True, write=write)
        return project_watcher_settings(project_filter({"project": project}), write=write)

    @app.route("/api/v1/projects/<project>/stamp-reviews", methods=("GET", "POST"))
    def project_stamp_reviews(project):
        retry = request.method == "POST"
        actor = current_actor(write=retry, required=retry)
        if marketplace or local_readonly:
            raise NotFound()
        project = project_filter({"project": project})
        if actor is None or not projects.manages(db(), project, actor["ledger_key"]):
            raise RequestError("Only this project's manager can manage its Stamp integration.", 403)
        repo = stamp_repositories.get(project)
        if not retry:
            return tasks_stamp.review_health(db(), project, repo)
        if not repo:
            raise RequestError("Ask the board operator to configure the Stamp repository for this project.", 409)
        pull = text(json_body({"pull"}), "pull", maximum=350)
        try:
            result = tasks_stamp.refresh_approvals(
                db(), stamp_reader, {project: project_extensions[project]}, pull, require_link=True,
            )
        except tasks_stamp.ReaderUnavailable as error:
            raise RequestError("Ask the board operator to install the Stamp CLI and check the service PATH.", 503) from error
        except RuntimeError as error:
            raise RequestError("Stamp could not read the pull request. Ask the board operator to verify repository read access.", 502) from error
        except ValueError as error:
            raise RequestError(str(error)) from error
        return {"result": result, "health": tasks_stamp.review_health(db(), project, repo)}

    def present_goal_owner_profiles(connection, items):
        records = items + [ticket for item in items for ticket in item.get("linked_work", ())]
        people = profiles.visible_by_keys(connection, [item["owner"] for item in records], base)
        for item in records:
            owner = item["owner"]
            profile = people.get(owner)
            item["owner_profile"] = {
                field: profile.get(field) if profile.get(field) != owner else None
                for field in ("name", "username", "kind", "avatar_url")
            } if profile else None
        return items

    def portal_goal_roster(connection, principal, project):
        if principal is None and (project is None or project == projects.DEFAULT) and project_roster is not None:
            return projects.roster_owners(connection, projects.writer_roster(connection, project_roster))
        return None

    def goal_evidence_visible(goal, roster):
        return roster is None or goal["project"] != projects.DEFAULT or goal["owner"] in roster

    def public_goal_list_health(connection, items, native_goal_ids):
        owners_by_project = {}
        for item in items:
            owners_by_project.setdefault(item["project"], set()).add(item["owner"])
        if project_roster is not None and projects.DEFAULT in owners_by_project:
            owners_by_project[projects.DEFAULT].intersection_update(portal_goal_roster(connection, None, projects.DEFAULT))
        visible = {
            (prefix, goal["ticket"]): goal
            for prefix, owners in owners_by_project.items()
            for report in goals.report_summaries(connection, prefix, sorted(owners)).values()
            for goal in report
        }
        for item in items:
            if item["goal_id"] in native_goal_ids:
                item.update(health_status="overdue" if item["deadline_missed"] else None, assessment=None)
                continue
            summary = visible.get((item["project"], item["legacy_ticket"]), {})
            item.update(health_status=summary.get("health_status"), assessment=summary.get("assessment"))

    def present_goal_list(connection, records, project, principal, projection, *, owner=None):
        if not records:
            return []
        if principal is not None or portal_reader:
            items = query(connection).goal_list_rows(records, project, owner=owner, answer_projection=projection)
            roster = portal_goal_roster(connection, principal, project)
            for item in items:
                if not goal_evidence_visible(item, roster):
                    item.update(health_status=None, assessment=None, latest_review=None)
                    item.pop("lifecycle_evidence", None)
            return present_goal_owner_profiles(connection, items)
        now = goal_outcomes.outcome_timestamp()
        native_goal_ids = {goal["goal_id"] for goal in records if goal["legacy_task_id"] is None}
        legacy_anchors = [
            {"id": goal["legacy_task_id"]} for goal in records
            if goal["state"] == "open" and goal["legacy_task_id"] is not None
        ]
        _, legacy_completions, _ = goal_cadence.review_history(connection, legacy_anchors)
        progress_targets = []
        summaries = goal_outcomes.list_inputs(connection, records, principal, progress_targets)
        items = [
            goal_outcomes.presented(connection, goal, principal, now, legacy_completions=legacy_completions,
                                    summary=summaries.get(goal["goal_id"]),
                                    progress_targets=progress_targets)
            for goal in records
        ]
        owner_progress.attach(connection, progress_targets, principal)
        public_goal_list_health(connection, items, native_goal_ids)
        for item in items:
            item["latest_review"] = None
        return present_goal_owner_profiles(connection, items)

    def goal_listing(connection, project, principal, projection):
        records = goal_outcomes.listing(connection, project, principal)
        records.extend(goal_outcomes.ticket_only_listing(connection, project, principal))
        return {"project": project, "items": present_goal_list(
            connection, records, project, principal, projection,
        )}

    @app.get("/api/v1/goals")
    def outcome_goals():
        current_actor(required=not portal_reader)
        principal = actor_key()
        scope = request.args if "project" in request.args or "scope" in request.args else {"scope": "all"}
        project = project_scope(scope, use_default=False)
        def render(projection):
            with tasks_storage.read(db()) as connection:
                return goal_listing(connection, project, principal, projection)

        return compatible_answer_read(render) if principal is not None or portal_reader else render(None)

    def visible_outcome_goal(connection, principal, goal_id, *, ticket=None, writing=False):
        goal = (goal_outcomes.read_for_ticket(connection, task_number(ticket), principal) if ticket is not None
                else goal_outcomes.read(connection, goal_id, principal))
        if goal is None:
            raise NotFound()
        require_visible_project(connection, goal["project"])
        if writing:
            require_active_project(connection, goal["project"])
        return goal

    def include_goal_work_setup(connection, goal, principal, result):
        if principal is not None:
            result["work_setup"] = goal_work_setup.present(
                connection, goal, result["schedules"], legacy_idle=result["idle_advance"]["enabled"],
            )
            result["idle_advance"]["enabled"] = result["work_setup"]["advance_mode"] == "idle"
            result["can_edit_work_setup"] = goal["state"] == "open" and goal_outcomes.can_edit(connection, goal, principal)

    def review_only_feedback(connection, goal, principal, now, *, schedules=None, setup=None):
        if goal is None or goal["state"] != "open":
            return {}
        number = goal["legacy_task_id"]
        stored = goals.read_work_setup(connection, goal["goal_id"])
        if number is not None and stored is None:
            # Legacy goals without a work setup can still advance through Explore.
            return {}
        if stored is not None and stored["advance_mode"] is None and stored["advance_owner"] != "others":
            # Keep the existing configuration warning for the compatibility "unset" value.
            return {}
        if schedules is None:
            schedules = goal_outcomes.visible_schedules(connection, goal, principal, now)
        if setup is None:
            criterion = goals.exploration_criterion(connection, number) if number is not None else goal["idle_criterion"]
            setup = goal_work_setup.present(connection, goal, schedules, legacy_idle=criterion is not None)
        if goal_work_setup.review_only(setup, schedules):
            return {"feedback": action_feedback(
                "advisory", "GOAL_REVIEW_ONLY_GUIDANCE", goal_work_setup.REVIEW_ONLY_GUIDANCE, field="advance_mode",
            )}
        return {}

    def show_outcome_goal(principal, goal_id=None, *, ticket=None, answer_projection=None):
        with tasks_storage.read(db()) as connection:
            goal = visible_outcome_goal(connection, principal, goal_id, ticket=ticket)
            readings = query(connection)
            signed = principal is not None
            evidence = partial(readings.goal_event_evidence, answer_projection=answer_projection)
            now = goal_outcomes.outcome_timestamp()
            if g.get("external_agent"):
                # The scheduling client needs the owned Goal and its clocks. A
                # linked ticket or relationship can belong to another project.
                if goal["owner"] != principal:
                    raise NotFound()
                result = goal_outcomes.presented(connection, goal, principal, now, detail=True, include_work=False)
                include_goal_work_setup(connection, goal, principal, result)
                return result
            result = goal_outcomes.presented(
                connection, goal, principal, now, detail=True, event_evidence=evidence if signed else None,
            )
            if goal["legacy_task_id"] is not None and not local_readonly and not marketplace:
                backing_task = ledger.get_task(connection, goal["legacy_task_id"])
                if projects.row_project(backing_task) == goal["project"]:
                    result["feedback"] = feedback_detail(connection, backing_task, g.get("actor"))
            result["routine_explore_paused"] = goals.exploration_pauses(
                connection, goal["owner"], now,
            )(goal["project"], goal["legacy_task_id"])
            include_goal_work_setup(connection, goal, principal, result)
            if (principal is not None or portal_reader) and not local_readonly:
                backing = goal["legacy_task_id"]
                if backing is not None and project_for_task(connection, backing) != goal["project"]:
                    result.update(relationships=[], can_add_relationships=False)
                else:
                    selected = relationship_goal(connection, g.get("actor"), goal)
                    result.update(relationship_detail(connection, g.get("actor"), selected))
            if result["linked_work"] and "legacy_work_ids" not in goal.keys():
                result["linked_work_dependencies"] = readings.dependency_edges(None, goal_id=goal["goal_id"])["items"]
            if signed:
                if result["ticket"] is not None:
                    mode = watches.watch_mode(connection, principal, goal["legacy_task_id"], scope="goal")
                    result.update(watching=mode != watches.WATCH_OFF, watch_mode=mode)
                result["can_transfer_owner"] = goal["state"] == "open" and project_writer_in_scope(
                    g.get("actor"), goal["project"],
                )
                if result["can_transfer_owner"]:
                    result["owner_transfer_advisory"] = goal_outcomes.owner_transfer_advisory(goal, principal)
            if signed or (portal_reader and goal_evidence_visible(
                goal, portal_goal_roster(connection, principal, goal["project"]),
            )):
                today = now.astimezone(goals.PACIFIC).date().isoformat()
                result.update(goal_list_evidence.goal_health(connection, goal, principal, today))
                result["outcome"] = goal_outcomes.presented_outcome(connection, goal, principal, evidence)
                result["reviews"] = goal_outcomes.presented_reviews(
                    connection, goal, principal, before=None, limit=goal_outcomes.REVIEW_PAGE_SIZE,
                    event_evidence=evidence,
                )
            return present_goal_owner_profiles(connection, [result])[0]

    @app.get("/api/v1/goals/<goal_id>")
    def outcome_goal(goal_id):
        current_actor(required=not portal_reader)
        return compatible_answer_read(lambda projection: show_outcome_goal(
            actor_key(), goal_id, answer_projection=projection,
        ))

    @app.get("/api/v1/tasks/<ticket>/goal")
    def ticket_outcome_goal(ticket):
        current_actor(required=not portal_reader)
        return compatible_answer_read(lambda projection: show_outcome_goal(
            actor_key(), ticket=ticket, answer_projection=projection,
        ))

    def show_outcome_goal_reviews(principal, goal_id, data, *, ticket=None):
        if principal is None and not portal_reader:
            raise RequestError("Sign in to open Goal Review outcomes.", 401)
        limit = integer(data.get("limit", goal_outcomes.REVIEW_PAGE_SIZE), "limit", maximum=100)
        event_id = integer(data["event_id"], "event_id") if "event_id" in data else None
        source = None
        before = None
        if cursor := text(data, "before", optional=True, maximum=1200):
            if event_id is not None:
                raise RequestError("Use event_id or a Review history cursor.")
            try:
                position = json.loads(cursor)
                if not isinstance(position, list):
                    raise ValueError
                source, at, key = position
                if not isinstance(source, str) or not isinstance(at, str) or not isinstance(key, str) or not key:
                    raise ValueError
                before = (at, key)
            except (TypeError, ValueError):
                raise RequestError("Provide a cursor returned by this goal's Review history.") from None
        with tasks_storage.read(db()) as connection:
            goal = visible_outcome_goal(connection, principal, goal_id, ticket=ticket)
            if not goal_evidence_visible(goal, portal_goal_roster(connection, principal, goal["project"])):
                raise NotFound()
            if before is not None and source != goal["goal_id"]:
                raise RequestError("Provide a cursor returned by this goal's Review history.")
            return goal_outcomes.presented_reviews(
                connection, goal, principal, before=before, limit=limit, event_evidence=query(connection).goal_event_evidence,
                event_id=event_id,
            )

    @app.get("/api/v1/goals/<goal_id>/reviews")
    def outcome_goal_reviews(goal_id):
        current_actor(required=not portal_reader)
        return show_outcome_goal_reviews(actor_key(), goal_id, request.args)

    @app.get("/api/v1/tasks/<ticket>/goal/reviews")
    def ticket_outcome_goal_reviews(ticket):
        current_actor(required=not portal_reader)
        return show_outcome_goal_reviews(actor_key(), None, request.args, ticket=ticket)

    def ticket_or_legacy_reference(data, legacy_field, *, ticket_field="ticket"):
        ticket = text(data, ticket_field, optional=True, maximum=80)
        legacy = text(data, legacy_field, optional=True, maximum=80)
        if (ticket is None) == (legacy is None):
            raise RequestError(f"Provide exactly one of {ticket_field} or {legacy_field}.")
        return ticket, legacy

    def change_ticket_goal(principal, ticket, data):
        change = text(data, "change", maximum=7)
        if change not in ("enable", "disable"):
            raise RequestError("Choose enable or disable.")
        deadline = text(data, "deadline", optional=True, maximum=10)
        completion_check = text(data, "completion_check", optional=True)
        if change == "disable" and (deadline is not None or completion_check is not None):
            raise RequestError("Deadline and completion check apply when converting to a Goal.")
        if deadline is not None:
            try:
                if date.fromisoformat(deadline).isoformat() != deadline:
                    raise ValueError
            except ValueError as error:
                raise RequestError("Provide the Goal deadline in YYYY-MM-DD format.") from error
        with tasks_storage.write(db()) as connection:
            number = task_number(ticket)
            task = ledger.find_task(connection, number)
            if task is None:
                raise NotFound()
            require_active_project(connection, projects.row_project(task))
            require_ticket_editable(task)
            try:
                goal_id, changed = goal_conversion.apply(connection, task, principal, change, deadline=deadline,
                                                         completion_check=completion_check)
            except PermissionError as error:
                raise RequestError(str(error), 403) from error
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            if changed:
                ledger.bump_revision(connection, projects.row_project(task))
            key = projects.row_reference(task)
            enabled = change == "enable"
            return {"ticket": key, "goal_id": goal_id, "enabled": enabled, "changed": changed,
                    "receipt": f"{key} · {'Goal' if enabled else 'Ordinary work'}"}

    @app.post("/api/v1/tasks/<ticket>/goal")
    def change_browser_ticket_goal(ticket):
        principal = current_actor(required=True, write=True)["ledger_key"]
        return change_ticket_goal(principal, ticket, json_body({"change", "deadline", "completion_check"}))

    def signed_goal_reference(connection, goal, ticket, *, ticket_field="ticket"):
        if ticket is not None:
            return {ticket_field: projects.for_task(connection, goal["legacy_task_id"]), "goal_id": goal["goal_id"]}
        return {"goal_id": goal["goal_id"]}

    def materialized_outcome_goal(connection, goal, principal):
        if "legacy_work_ids" in goal.keys():
            number = goal["legacy_task_id"]
            goal_outcomes.materialize_created_goal(connection, goal["project"], number)
            return goal_outcomes.read_for_ticket(connection, number, principal)
        return goal

    def transfer_outcome_owner(actor, goal_id, data, *, ticket=None):
        principal = actor["ledger_key"]
        expected_owner = text(data, "expected_owner", maximum=160)
        new_owner = text(data, "owner", maximum=160)
        with tasks_storage.write(db()) as connection:
            goal = visible_outcome_goal(connection, principal, goal_id, ticket=ticket, writing=True)
            project = goal["project"]
            if not project_writer_in_scope(actor, project):
                raise RequestError("Goal transfer requires write access to this project.", 403)
            owner = require_person(new_owner, project=project)
            note = parse_writing_text(data, "note", recommendation=workflow_settings.effective(
                connection, project,
            )["writing_recommendation"])
            now = ledger.timestamp()
            try:
                receipt = goal_outcomes.transfer_owner(
                    connection, goal, principal, owner, expected_owner=expected_owner, note=note, at=now,
                )
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            if receipt["changed"]:
                audit.record(connection, scope="private", actor=principal, operation="transfer-goal-owner",
                             record_type="goal", record_id=receipt["goal_id"], at=now)
                ledger.bump_revision(connection, project)
            reference = signed_goal_reference(connection, goal, ticket)
            label = reference.get("ticket", receipt["goal_id"])
            return {**reference, **receipt, "receipt": f"{label} · Goal owner transferred"}

    @app.post("/api/v1/goals/<goal_id>/ownership")
    @app.post("/api/v1/tasks/<ticket>/goal/ownership")
    def outcome_owner_transfer(goal_id=None, ticket=None):
        actor = current_actor(required=True, write=True)
        return transfer_outcome_owner(
            actor, goal_id, json_body({"owner", "expected_owner", "note", "force_text"}), ticket=ticket,
        )

    def change_outcome_work(principal, goal_id, data, *, goal_ticket=None):
        change = text(data, "change", maximum=6)
        if change not in ("link", "unlink"):
            raise RequestError("Choose link or unlink.")
        ticket = text(data, "ticket", maximum=32)
        with tasks_storage.write(db()) as connection:
            goal = visible_outcome_goal(connection, principal, goal_id, ticket=goal_ticket, writing=True)
            project = goal["project"]
            if not goal_outcomes.can_edit(connection, goal, principal):
                raise RequestError("Only the goal owner or project manager can change its linked work.", 403)
            if goal["legacy_task_id"] is not None:
                require_ticket_editable(ledger.get_task(connection, goal["legacy_task_id"]))
            if goal_outcomes.returned_to_work(connection, goal):
                raise RequestError("This Goal has returned to ordinary work.", 409)
            number = task_number(ticket)
            task = ledger.find_task(connection, number)
            if task is None:
                raise NotFound()
            if (projects.row_project(task) != project or ledger.is_knowledge(task) or number == goal["legacy_task_id"]
                    or (change == "link" and ledger.task_goal_kind(connection, number))):
                raise RequestError("Choose a work ticket in the goal's project.", 409)
            try:
                goal = materialized_outcome_goal(connection, goal, principal)
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            goal_id = goal["goal_id"]
            changed = goal_outcomes.change_link(connection, goal_id, number, change)
            if changed:
                audit.record(connection, scope="private", actor=principal, operation=f"{change}-goal-work",
                             record_type="goal_work", record_id=f"{goal_id}/{number}", at=ledger.timestamp())
                ledger.bump_revision(connection, project)
            work = goal_outcomes.linked_work(connection, goal_id, principal)
            reference = signed_goal_reference(connection, goal, goal_ticket, ticket_field="goal_ticket")
            return {**reference, "ticket": projects.row_reference(task), "linked": change == "link",
                    "changed": changed, "linked_work": present_goal_owner_profiles(connection, work)}

    @app.post("/api/v1/goals/<goal_id>/work")
    @app.post("/api/v1/tasks/<goal_ticket>/goal/work")
    def update_outcome_work(goal_id=None, goal_ticket=None):
        principal = current_actor(required=True, write=True)["ledger_key"]
        return change_outcome_work(principal, goal_id, json_body({"ticket", "change"}), goal_ticket=goal_ticket)

    def goal_assessment(data, *, allow_incomplete=False):
        if "assessment" not in data:
            return None
        value = data["assessment"]
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                value = None
        fields = {"status": 12, "reason": 500, "next_action": 500}
        if not isinstance(value, dict) or value.keys() - fields.keys():
            raise RequestError("Provide an assessment with status, reason and next_action.")
        if allow_incomplete:
            value = {field: raw for field, raw in value.items()
                     if raw is not None and (not isinstance(raw, str) or raw.strip())}
        assessment = {field: text(value, field, maximum=fields[field])
                      for field in (value if allow_incomplete else fields)}
        if assessment.get("status") not in (None, "on_track", "at_risk"):
            raise RequestError("Choose on_track or at_risk for a Goal assessment.")
        return assessment

    def force_without_goal_assessment(data):
        value = data.get("force_without_assessment", False)
        if value is True or value == "true":
            return True
        if value is False or value == "false":
            return False
        raise RequestError("force_without_assessment must be true or false.")

    def save_goal_assessment(principal, data):
        ticket, goal_id = ticket_or_legacy_reference(data, "goal_id")
        assessment = goal_assessment(data)
        links = one_link(data)
        if assessment is None or not links:
            raise RequestError("Provide a Goal assessment and an evidence URL.")
        request_key = text(data, "request_key", optional=True, maximum=120)
        with tasks_storage.write(db()) as connection:
            goal = visible_outcome_goal(connection, principal, goal_id, ticket=ticket, writing=True)
            project = goal["project"]
            if goal["owner"] != principal:
                raise RequestError("Only the goal owner can record its health assessment.", 403)
            if goal["state"] != "open":
                raise RequestError("Choose an open Goal.", 409)
            for _, url in links:
                if related := internal_link_project(connection, url):
                    require_visible_project(connection, related)
                    require_same_ring(connection, project, related)
            try:
                receipt, changed = goal_outcomes.record_assessment(
                    connection, goal, assessment, links, request_key, ledger.timestamp(),
                )
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            if changed:
                ledger.bump_revision(connection, project)
            return {
                "goal_id": goal["goal_id"], **receipt,
                "receipt": f"{goal['goal_id']} · Goal health assessed",
                "url": f"{base}/#event-{receipt['event_id']}-log",
            }

    def write_outcome_run(principal, goal_id, stage, data, *, ticket=None):
        key = text(data, "key", maximum=200, strip=False)
        fields = activity_text(data, "log") if stage == "complete" else {}
        assessment = goal_assessment(data, allow_incomplete=True)
        force_without_assessment = force_without_goal_assessment(data)
        links = one_link(data)
        with tasks_storage.write(db()) as connection:
            goal = visible_outcome_goal(connection, principal, goal_id, ticket=ticket, writing=True)
            project = goal["project"]
            if goal["owner"] != principal:
                raise RequestError("Only the goal owner can start or complete its runs.", 403)
            for _, url in links:
                if related := internal_link_project(connection, url):
                    require_visible_project(connection, related)
                    require_same_ring(connection, project, related)
            try:
                receipt, changed = goal_outcomes.record_run_transition(
                    connection, goal, key, stage, ledger.timestamp(), fields.get("note"), fields.get("details"), links,
                    assessment=assessment, force_without_assessment=force_without_assessment,
                )
            except LookupError as error:
                raise NotFound() from error
            except goals.ReviewAssessmentConfirmation:
                raise
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            if changed:
                ledger.bump_revision(connection, project)
            result = {**signed_goal_reference(connection, goal, ticket), **receipt}
        if changed and stage == "complete" and push_delivery:
            push_delivery.submit("watched", goal["legacy_task_id"], receipt["event_id"], goal_only=True)
        return result

    @app.post("/api/v1/goals/<goal_id>/runs/<any(start,complete):stage>")
    @app.post("/api/v1/tasks/<ticket>/goal/runs/<any(start,complete):stage>")
    def outcome_run_action(stage, goal_id=None, ticket=None):
        principal = current_actor(required=True, write=True)["ledger_key"]
        fields = ({"key", "note", "details", "url", "label", "assessment", "force_without_assessment"}
                  if stage == "complete" else {"key"})
        return write_outcome_run(principal, goal_id, stage, json_body(fields), ticket=ticket)

    def final_decision_goal(connection, goal_id, principal, *, owner=False, ticket=None):
        goal = visible_outcome_goal(connection, principal, goal_id, ticket=ticket, writing=True)
        if owner and goal["owner"] != principal:
            raise RequestError("Only the goal owner can request its final report decision.", 403)
        return goal

    def propose_goal_final_report(actor, goal_id, data, *, ticket=None):
        principal = actor["ledger_key"]
        key = text(data, "key", maximum=200, strip=False)
        completed = integer(data.get("completed_event_id"), "completed_event_id")
        recipient = text(data, "recipient", maximum=160)
        with tasks_storage.read(db()) as connection:
            goal = final_decision_goal(connection, goal_id, principal, owner=True, ticket=ticket)
            require_ring_member(connection, goal["project"], recipient)
        recipient = question_recipient(actor, None, recipient)
        with tasks_storage.write(db()) as connection:
            goal = final_decision_goal(connection, goal_id, principal, owner=True, ticket=ticket)
            require_ring_member(connection, goal["project"], recipient)
            try:
                changed = goal_outcomes.request_final_decision(connection, goal, key, completed, recipient, ledger.timestamp())
            except LookupError as error:
                raise NotFound() from error
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            if changed:
                ledger.bump_revision(connection, goal["project"])
            return {**signed_goal_reference(connection, goal, ticket), "key": key,
                    "final_report_decision": goal_outcomes.final_decision(connection, goal, key, principal)}

    @app.post("/api/v1/goals/<goal_id>/runs/final-report")
    @app.post("/api/v1/tasks/<ticket>/goal/runs/final-report")
    def request_goal_final_report(goal_id=None, ticket=None):
        actor = current_actor(required=True, write=True)
        return propose_goal_final_report(actor, goal_id, json_body({"key", "completed_event_id", "recipient"}), ticket=ticket)

    @app.post("/api/v1/goals/<goal_id>/runs/final-decision")
    @app.post("/api/v1/tasks/<ticket>/goal/runs/final-decision")
    def answer_goal_final_report(goal_id=None, ticket=None):
        principal = current_actor("human", write=True, required=True)["ledger_key"]
        data = json_body({"key", "request_id", "choice"})
        key = text(data, "key", maximum=200, strip=False)
        request_id = integer(data.get("request_id"), "request_id")
        choice = text(data, "choice", maximum=8)
        if choice not in goal_outcomes.FINAL_DECISION_CHOICES:
            raise RequestError("Choose Continue or Stop.")
        with tasks_storage.write(db()) as connection:
            goal = final_decision_goal(connection, goal_id, principal, ticket=ticket)
            try:
                changed = goal_outcomes.answer_final_decision(connection, goal, key, request_id, principal, choice,
                                                              ledger.timestamp())
            except LookupError as error:
                raise NotFound() from error
            except PermissionError as error:
                raise RequestError(str(error), 403) from error
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            if changed:
                ledger.bump_revision(connection, goal["project"])
            return {**signed_goal_reference(connection, goal, ticket), "key": key,
                    "final_report_decision": goal_outcomes.final_decision(connection, goal, key, principal)}

    def goal_schedule_instant(data, field, *, optional=False):
        value = text(data, field, optional=optional, maximum=35)
        if value is None:
            return None
        try:
            instant = datetime.fromisoformat(value)
            if instant.tzinfo is None or instant.microsecond:
                raise ValueError
            return tasks_recurring.utc_text(instant.astimezone(timezone.utc))
        except (ValueError, OverflowError) as error:
            raise RequestError(f"Provide {field} with a UTC offset and whole seconds.") from error

    def handoff_review_clock(principal, data):
        ticket, goal_id = ticket_or_legacy_reference(data, "goal_id")
        schedule_id = text(data, "schedule_id", maximum=80)
        due = goal_schedule_instant(data, "due_at")
        expected = text(data, "digest", optional=True, maximum=64)
        if expected is not None and not re.fullmatch("[0-9a-f]{64}", expected):
            raise RequestError("Send the exact digest from the reviewed plan.")
        try:
            definition_id = (tasks_recurring.recurrence_id(data["definition_id"]) if "definition_id" in data else None)
        except ValueError as error:
            raise RequestError(str(error)) from error
        transaction = tasks_storage.write if expected is not None else tasks_storage.read
        with transaction(db()) as connection:
            goal = visible_outcome_goal(connection, principal, goal_id, ticket=ticket, writing=expected is not None)
            source_number = task_number(data["source_ticket"])
            try:
                if definition_id is None:
                    attached = ledger.ticket_recurrence_definition(connection, source_number)
                    if attached is None:
                        raise ValueError("Provide the historical definition ID for an unbound source schedule.")
                    definition_id = attached["id"]
                definition, source = review_clock_handoff.source_scope(
                    connection, principal, goal, definition_id, source_number,
                )
                receipt, changed = review_clock_handoff.handoff(
                    connection, principal, goal, definition, source, due, schedule_id, expected,
                    tasks_recurring.utc(ledger.timestamp()),
                )
            except LookupError as error:
                raise NotFound() from error
            except PermissionError as error:
                raise RequestError(str(error), 403) from error
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            if changed:
                ledger.bump_revision(connection, goal["project"])
            if "event_id" in receipt:
                receipt["url"] = f"{base}/#event-{receipt['event_id']}-{receipt['correction_action']}"
            return {**receipt, **signed_goal_reference(connection, goal, ticket)}

    def save_outcome_schedule(principal, goal_id, schedule_id, data, *, signed=False, ticket=None):
        request_key = text(data, "request_key", optional=True, maximum=120)
        if schedule_id is not None and request_key is not None:
            raise RequestError("Use request_key only to create a schedule.")
        action, state, cadence = (text(data, field, maximum=10) for field in ("action", "state", "cadence"))
        if action not in ("advance", "review") or state not in ("active", "paused", "canceled"):
            raise RequestError("Choose an Advance or Review schedule with a supported state.")
        zone = time_zone_arg({"time_zone": text(data, "time_zone", maximum=80)})
        local_time = hours = anchor = None
        if cadence == "daily" and not any(data.get(field) is not None for field in ("cadence_hours", "anchor_at")):
            local_time = text(data, "local_time", maximum=5)
            if not goal_cadence.REVIEW_TIME.fullmatch(local_time):
                raise RequestError("Provide a daily local_time in HH:MM.")
        elif cadence == "interval" and data.get("local_time") is None:
            hours = integer(data.get("cadence_hours"), "cadence_hours", maximum=8760)
            anchor = goal_schedule_instant(data, "anchor_at")
            try:
                tasks_recurring.checked_slot(tasks_recurring.utc(anchor), hours)
            except ValueError as error:
                raise RequestError(str(error)) from error
        else:
            raise RequestError("Choose daily local time or an anchored interval.")
        config = {"action": action, "state": state, "cadence": cadence, "time_zone": zone.key,
                  "local_time": local_time, "cadence_hours": hours, "anchor_at": anchor,
                  "stop_after": goal_schedule_instant(data, "stop_after", optional=True),
                  "prompt": text(data, "prompt", optional=True)}
        now = goal_outcomes.outcome_timestamp()
        with tasks_storage.write(db()) as connection:
            goal = visible_outcome_goal(connection, principal, goal_id, ticket=ticket, writing=True)
            if not goal_outcomes.can_edit(connection, goal, principal):
                raise RequestError("Only the goal owner or project manager can change its schedules.", 403)
            if goal_outcomes.returned_to_work(connection, goal):
                raise RequestError("This Goal has returned to ordinary work.", 409)
            try:
                goal = materialized_outcome_goal(connection, goal, principal)
                saved_id, changed = goal_outcomes.save_schedule(
                    connection, goal["goal_id"], schedule_id, config, now, request_key=request_key, reuse=True,
                )
                if action == "review":
                    changed = goal_work_setup.attach_initial_review(connection, goal, saved_id, now) or changed
            except LookupError as error:
                raise NotFound() from error
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            if changed:
                audit.record(connection, scope="private", actor=principal, operation="save-goal-schedule",
                             record_type="goal_schedule", record_id=saved_id, at=ledger.timestamp())
                ledger.bump_revision(connection, goal["project"])
            if signed:
                schedules = goal_outcomes.visible_schedules(connection, goal, principal, now)
                schedule = next((item for item in schedules if item["schedule_id"] == saved_id), None)
                if schedule is None:
                    raise NotFound()
                return {**signed_goal_reference(connection, goal, ticket), "schedule_id": saved_id,
                        "schedule": schedule, "changed": changed,
                        **({"reused": True} if schedule_id is None and not changed else {}),
                        **review_only_feedback(connection, goal, principal, now, schedules=schedules)}
            result = goal_outcomes.presented(connection, goal, principal, now, detail=True)
            return {"goal": present_goal_owner_profiles(connection, [result])[0],
                    **review_only_feedback(connection, goal, principal, now, schedules=result["schedules"])}

    @app.post("/api/v1/goals/<goal_id>/schedules")
    @app.patch("/api/v1/goals/<goal_id>/schedules/<schedule_id>")
    @app.post("/api/v1/tasks/<ticket>/goal/schedules")
    @app.patch("/api/v1/tasks/<ticket>/goal/schedules/<schedule_id>")
    def write_outcome_schedule(goal_id=None, schedule_id=None, ticket=None):
        principal = current_actor(required=True, write=True)["ledger_key"]
        data = json_body({"action", "state", "cadence", "time_zone", "local_time", "cadence_hours",
                          "anchor_at", "stop_after", "prompt", "request_key"})
        return save_outcome_schedule(principal, goal_id, schedule_id, data, ticket=ticket)

    def save_goal_work_setup(principal, goal_id, data, *, ticket=None):
        try:
            data = goal_work_setup.validate(data)
        except ValueError as error:
            raise RequestError(str(error)) from error
        now = goal_outcomes.outcome_timestamp()
        with tasks_storage.write(db()) as connection:
            goal = visible_outcome_goal(connection, principal, goal_id, ticket=ticket, writing=True)
            if not goal_outcomes.can_edit(connection, goal, principal):
                raise RequestError("Only the Goal owner or project manager can save its work setup.", 403)
            if goal["state"] != "open":
                raise RequestError("Choose an open Goal.", 409)
            try:
                goal = materialized_outcome_goal(connection, goal, principal)
                assert goal is not None
                changed = goal_work_setup.save(connection, goal, data, now)
            except (LookupError, ValueError) as error:
                raise RequestError(str(error), 409) from error
            if changed:
                audit.record(connection, scope="private", actor=principal, operation="save-goal-work-setup",
                             record_type="goal", record_id=goal["goal_id"], at=ledger.timestamp())
                ledger.bump_revision(connection, goal["project"])
            result = goal_outcomes.presented(connection, goal, principal, now, detail=True,
                                             include_work=g.get("external_agent") is None)
            include_goal_work_setup(connection, goal, principal, result)
            response = {"goal": present_goal_owner_profiles(connection, [result])[0], "changed": changed,
                        **review_only_feedback(connection, goal, principal, now, schedules=result["schedules"],
                                               setup=result["work_setup"])}
            if "feedback" not in response and (advisory := result["work_setup"]["advisory"]):
                response["feedback"] = action_feedback("warning", "GOAL_ADVANCE_UNCONFIGURED", advisory["message"],
                                                       field="advance_mode")
            return response

    @app.put("/api/v1/goals/<goal_id>/work-setup")
    def write_goal_work_setup(goal_id):
        principal = current_actor(required=True, write=True)["ledger_key"]
        return save_goal_work_setup(principal, goal_id, json_body(goal_work_setup.FIELDS))

    @app.put("/api/v1/tasks/<ticket>/goal/work-setup")
    def write_ticket_goal_work_setup(ticket):
        principal = current_actor(required=True, write=True)["ledger_key"]
        return save_goal_work_setup(principal, None, json_body(goal_work_setup.FIELDS), ticket=ticket)

    @app.get("/api/v1/schedules")
    def schedules():
        view = text(request.args, "view", optional=True, maximum=4)
        if view not in (None, "team"):
            raise RequestError("Choose view=team or omit view for your schedules.")
        actor = current_actor(required=view == "team" and not portal_reader)
        project = project_scope(request.args)
        with tasks_storage.read_with_schema_cache(db()):
            return query().schedules(project, actor["ledger_key"] if actor else None, team=view == "team")

    @app.get("/api/v1/schedules/<identifier>")
    def recurring_schedule(identifier):
        current_actor(required=not portal_reader)
        number = record_id(identifier, "R-", "Recurring ID")
        with tasks_storage.read(db()):
            project = project_filter(request.args)
            schedule = query().schedule_detail(number, actor_key(), project)
        if schedule is None:
            raise NotFound()
        return schedule

    @app.get("/api/v1/tasks/<ticket>/recurrence")
    def ticket_recurring_schedule(ticket):
        current_actor(required=not portal_reader)
        with tasks_storage.read(db()) as connection:
            project = project_filter(request.args)
            schedule = query(connection).schedule_detail_for_ticket(task_number(ticket), actor_key(), project)
        if schedule is None:
            raise NotFound()
        return schedule

    def save_goal_schedule(owner, number, change, value, *, cadence_hours=None, next_at=None):
        try:
            with tasks_storage.write(db()) as connection:
                require_active_project(connection, require_visible_task(connection, number))
                if change is None:
                    saved = goal_cadence.save_review_time(connection, owner, number, value)
                else:
                    saved = goal_cadence.change_schedule(
                        connection, owner, number, change, value, cadence_hours=cadence_hours, next_at=next_at,
                    )
                goal = goal_outcomes.bound_to_ticket(connection, number)
                return {**saved, **review_only_feedback(connection, goal, owner, goal_outcomes.outcome_timestamp())}
        except ValueError as error:
            raise RequestError(str(error)) from error
        except PermissionError as error:
            raise RequestError(str(error), 403) from error

    @app.post("/api/v1/schedules/goals/<identifier>/review-time")
    def schedule_goal_review_time(identifier):
        actor = current_actor(write=True)
        data = json_body({"time"})
        return save_goal_schedule(actor["ledger_key"], task_number(identifier), None, data.get("time"))

    @app.post("/api/v1/schedules/<number>/state")
    def recurring_schedule_state(number):
        actor = current_actor(write=True)
        data = json_body({"change", "next_at", "note"})
        return change_recurring(actor, data, number)

    @app.post("/api/v1/schedules/<number>/complete-review")
    def recurring_schedule_review(number):
        actor = current_actor(write=True, required=True)
        return complete_recurring(actor, number, json_body(
            {"note", "details", "label", "url", "review_ready_event_id"}, writing=True,
        ))

    @app.post("/api/v1/schedules/maintenance")
    def maintenance_schedule():
        actor = current_actor(write=True)
        data = json_body({"project", "owner", "cadence_hours", "next_at", "state", "members"})
        text(data, "project", maximum=8)
        return change_maintenance(actor, data, project_filter(data))

    @app.get("/api/v1/deploy-queue")
    def deploy_queue():
        current_actor()
        project = project_filter(request.args, use_default=True)
        if not projects.release_queue_enabled(project):
            raise NotFound()
        return releases.queue(db(), **page_args(request.args))

    @app.get("/api/v1/merge-queue")
    def merge_queue():
        current_actor()
        project = project_filter(request.args, use_default=True)
        if not projects.merge_queue_enabled(project):
            raise NotFound()
        connection = db()
        result = merges.queue(connection, current_tasks=ledger.current_tasks_sql(connection),
                              project=project, **page_args(request.args))
        owners = profiles.visible_by_keys(connection, [item["owner"] for item in result["items"]], base)
        for item in result["items"]:
            item["owner_profile"] = owners.get(item["owner"])
        return result

    @app.get("/api/v1/team-briefing")
    def team_briefing_read():
        actor = current_actor()
        with tasks_storage.read(db()):
            result = team_briefing.read(
                query(), project_scope(request.args), ledger.timestamp(),
                can_answer=can_resolve_ticket_request(actor),
                enrollments=runtime_enrollments if shared_stats_reader() else {}, roster=project_roster,
            )
        return result, {"Cache-Control": "no-store"}

    @app.get("/api/v1/overview")
    def overview():
        actor = current_actor()
        with tasks_storage.read(db()):
            project = project_scope(request.args)
            result = query().overview(
                now_before=page_args(request.args, "now_before")["before"],
                decisions_before=page_args(request.args, "decisions_before")["before"],
                limit=page_args(request.args)["limit"],
                recipient=actor["ledger_key"] if actor is not None and actor["kind"] == "human" else None,
                project=project,
            )
            if project in github_merge_projects:
                result.pop("merge_queue", None)
            return result

    def watcher_task_id(connection):
        if watcher_measurement_ticket is not None:
            try:
                return projects.resolve(connection, watcher_measurement_ticket)
            except LookupError:
                pass
        return None

    def read_runtime_timeline(connection, project, start, end, now, *, visible_agents=None):
        require_visible_project(connection, project)
        if not shared_stats_reader() or project not in runtime_enrollments:
            raise NotFound()
        roster = (project_roster or {}) if project == projects.DEFAULT else {}
        return runtime_observations.listing(connection, project, roster, principal=actor_key(),
                                            subjects=runtime_enrollments[project], start=start, end=end, now=now,
                                            visible_agents=visible_agents)

    def runtime_timeline_range(data):
        try:
            start = runtime_observations.utc(text(data, "from", maximum=40))
            end = runtime_observations.utc(text(data, "to", maximum=40))
            if start.microsecond or end.microsecond or not timedelta(0) < end - start <= runtime_observations.RETENTION:
                raise ValueError
        except ValueError as error:
            raise RequestError("Choose a positive UTC range up to seven days.") from error
        return start, end

    def read_stats_delivery_latency(connection, project, start, end):
        if actor_key() is None or g.get("personal_agent_api"):
            raise NotFound()
        return tasks_delivery_latency.snapshot(connection, start, end, project=project, principal=actor_key())

    def shared_stats_reader():
        return not g.get("personal_agent_api") and (actor_key() is not None or portal_reader)

    @app.get("/api/v1/stats/runtime")
    def stats_runtime():
        current_actor(required=not portal_reader)
        if len(request.args.getlist("project")) != 1 or not request.args["project"]:
            raise RequestError("Choose one project.")
        project = project_filter(request.args)
        start, end = runtime_timeline_range(request.args)
        now = runtime_observations.utc(ledger.timestamp())
        with tasks_storage.read(db()) as connection:
            return read_runtime_timeline(connection, project, start, end, now)

    @app.get("/api/v1/stats/readings")
    def stats_readings():
        current_actor()
        if not shared_stats_reader():
            raise NotFound()
        series = request.args.get("series")
        period = request.args.get("period")
        start, end = runtime_timeline_range(request.args)
        if period not in tasks_stats.PERIODS:
            raise RequestError("Choose an hour, day, or week.")
        count, width = tasks_stats.PERIODS[period]
        if (end - start).total_seconds() != count * width:
            raise RequestError("Choose the displayed Stats window.")
        with tasks_storage.read(db()) as connection:
            project = project_filter(request.args)
            if series == "runtime":
                now = runtime_observations.utc(ledger.timestamp())
                if project is not None:
                    return read_runtime_timeline(connection, project, start, end, now)
                return runtime_observations.all_projects(
                    connection, runtime_enrollments, project_roster or {},
                    principal=actor_key(), start=start, end=end, now=now,
                )
            if series == "shared":
                if project and ring1.private(connection, project):
                    raise NotFound()
            elif series != "scoped" or actor_key() is None:
                raise NotFound()
            return tasks_delivery_latency.snapshot(
                connection, runtime_observations.timestamp(start), runtime_observations.timestamp(end),
                project=project, principal=actor_key(), shared=series == "shared", bucket_seconds=width,
            )

    @app.get("/api/v1/stats/counts", defaults={"counts_only": True})
    @app.get("/api/v1/stats")
    def stats(counts_only=False):
        actor = current_actor()
        period = request.args.get("period", "day")
        if period not in tasks_stats.PERIODS:
            raise RequestError("Choose an hour, day, or week.")
        with tasks_storage.read(db()) as connection:
            project = project_filter(request.args)
            if counts_only:
                return tasks_stats.snapshot(connection, period, project=project, principal=actor_key(), counts_only=True)
            shared_details = shared_stats_reader()
            result = tasks_stats.snapshot(
                connection, period, base=base, watcher_task=watcher_task_id(connection), project=project,
                principal=actor_key(), include_human_attention=shared_details,
            )
            if shared_details:
                start = runtime_observations.utc(result["from"])
                end = runtime_observations.utc(result["to"])
                now = runtime_observations.utc(ledger.timestamp())
                visible_agents = None
                visible = None
                if project is None:
                    # Share enrollment only within this snapshot. Each consumer reads its own window.
                    if tasks_storage.reuse_stats_agents(connection):
                        visible = tuple(runtime_observations._visible_enrollments(
                            connection, runtime_enrollments, project_roster or {}, actor_key(),
                        ))
                    result["runtime_timeline"] = runtime_observations.all_projects(
                        connection, runtime_enrollments, project_roster or {},
                        principal=actor_key(), start=start, end=end, now=now, visible=visible,
                    )
                elif project in runtime_enrollments:
                    # project_filter already authorized this scope inside the read transaction.
                    # Share only the visible roster. Health has a separate observation window.
                    if (project == projects.DEFAULT and period == "day" and request.args.get("readings") == "summary"
                            and actor is None and actor_key() is None and portal_reader
                            and runtime_enrollments[project] and tasks_storage.reuse_stats_agents(connection)
                            and not ring1.private(connection, project)):
                        visible_agents = runtime_observations.project_agents(
                            connection, project, project_roster or {}, principal=None,
                        )
                    result["runtime_timeline"] = read_runtime_timeline(
                        connection, project, start, end, now, visible_agents=visible_agents,
                    )
                result["reporter_health"] = runtime_observations.reporter_health(
                    connection, runtime_enrollments, project_roster or {}, project=project, principal=actor_key(), now=now,
                    visible_agents=visible_agents, visible=visible,
                )
                result["subagent_parallelism"], result["runtime_metrics"] = tasks_stats.subagent_parallelism(
                    connection, result, project=project, principal=actor_key(),
                )
            if shared_details and actor_key() is not None:
                result["delivery_latency"] = read_stats_delivery_latency(
                    connection, project, result["from"], result["to"],
                )
            if shared_details and (project is None or not ring1.private(connection, project)):
                result["shared_delivery_latency"] = tasks_delivery_latency.snapshot(
                    connection, result["from"], result["to"], project=project, principal=actor_key(), shared=True,
                )
            if request.args.get("readings") == "summary":
                result["readings_on_demand"] = True
                for agent in result.get("runtime_timeline", {}).get("agents", []):
                    for interval in agent["intervals"]:
                        interval["reading_count"] = len(interval.pop("readings"))
            # The optional board-wide snapshot stays out of periodic Stats reads.
            if personal_api_enabled and shared_details and actor_key() is not None and not g.get("external_agent"):
                result["can_read_agent_usage"] = True
            result["integrations"] = integration_stats.snapshot(
                connection, (result["from"], result["to"]), project=project,
                actor=actor["ledger_key"] if actor else None,
                github_enabled=github_reader is not None, project_extensions=project_extensions,
                covered_projects=stats_github_coverage_projects,
            )
            return result

    @app.get("/api/v1/tasks")
    def tasks():
        actor = current_actor()
        args = request.args
        states = tuple(dict.fromkeys(status_arg({"state": value}) for value in args.getlist("state")))
        state = states[0] if len(states) == 1 else None
        search = text(args, "q", optional=True, maximum=160)
        owner = text(args, "dri", optional=True, maximum=160)
        if "unassigned" in args:
            if args["unassigned"] != "true" or owner is not None:
                raise RequestError("Use unassigned=true without an owner filter.")
            owner = ""
        project = project_scope(args)
        tag = tag_filter(args)
        if tag is not None and project is None:
            raise RequestError("Choose one project when filtering by tag.")
        if args.get("open_for_feedback") not in (None, "true"):
            raise RequestError("Use open_for_feedback=true to find records accepting feedback.")
        work = args.get("current_work")
        unfinished = args.get("unfinished")
        watching = args.get("watching")
        if work not in (None, "all") or unfinished not in (None, "true"):
            raise RequestError("Use current_work=all or unfinished=true.")
        if watching is not None and (watching != "true" or not (work or unfinished)):
            raise RequestError("Use watching=true with a current-work or unfinished filter.")
        watcher = current_actor(required=True)["ledger_key"] if watching else None
        return compatible_answer_read(lambda projection: query().tasks(
            state=state, states=states if len(states) > 1 else (), dri=owner,
            dri_group=dri_group(args, project, owner),
            waiting_on=text(args, "waiting_on", optional=True, maximum=160),
            search=search, project=project, tag=tag, hide_requests=args.get("hide_requests") == "true",
            include_last_activity=args.get("include_last_activity") == "true",
            open_for_feedback=args.get("open_for_feedback") == "true",
            exclude_goals=args.get("exclude_goals") == "true",
            current_work=work == "all", unfinished=unfinished == "true",
            include_activity_marks=unfinished == "true" and args.get("include_activity_marks") in ("true", "recent"),
            recent_activity=args.get("include_activity_marks") == "recent",
            summary_personal_owner=actor["ledger_key"] if actor and actor["kind"] == "human" else None,
            watching_viewer=watcher, answer_projection=projection, **queue_page_args(args, state),
        ))

    def typed_search(data, answer_projection, *, include_rank=False):
        kind = text(data, "type", optional=True, maximum=9)
        if kind not in (None, *SEARCH_RESULT_TYPES):
            raise RequestError("Choose ticket, activity, or knowledge search.")
        ticket = text(data, "ticket", optional=True, maximum=32)
        activity_type = text(data, "activity_type", optional=True, maximum=64)
        text_contains = text(data, "text_contains", optional=True, maximum=160)
        filtered = any(value is not None for value in (ticket, activity_type, text_contains))
        if filtered and kind != "activity":
            raise RequestError("Choose Activity search to use these filters.")
        search = text(data, "q", optional=filtered, maximum=160)
        if ticket is not None:
            ticket = task_number(ticket)
            if require_visible_task(db(), ticket) is None:
                raise NotFound()
        before = text(data, "before", optional=True, maximum=32)
        cursor = None
        if before is not None:
            value, _, source = before.partition(":")
            if source not in SEARCH_RESULT_TYPES:
                raise RequestError("Use the cursor returned by search.")
            cursor = integer(value, "search cursor"), source
        return query().search_results(
            search, project=project_scope(data, use_default=False),
            kind=kind, before=cursor, limit=integer(data.get("limit", 20), "limit", maximum=100),
            answer_projection=answer_projection, include_rank=include_rank, ticket=ticket,
            activity_type=activity_type, text_contains=text_contains,
        )

    def typed_search_detail(actor, reference, answer_projection):
        kind, _, value = reference.partition(":")
        if kind not in SEARCH_RESULT_TYPES:
            raise RequestError("Use the exact typed reference returned by search.")
        number = integer(value, "result ID")
        if kind == "activity":
            item = read_activity_event(number, answer_projection)
            if item["action"] == "deleted":
                raise RequestError("Activity event not found.", 404)
        elif kind == "knowledge":
            require_visible_task(db(), number)
            args = {"entry": number, "project": None, "search": None, "limit": 1, "before": None}
            board = query()
            result = board.public_knowledge(**args) if actor is None else board.maintained_decisions(
                actor=actor["ledger_key"], project_writer=lambda project: project_writer_in_scope(actor, project), **args,
            )
            item = knowledge_entry_detail(result, actor)
        else:
            item = detail(number, actor, answer_projection=answer_projection)
            if item["task"]["record_kind"] == "knowledge":
                raise NotFound()
        return {"type": kind, "ref": f"{kind}:{number}", "item": item}

    @app.get("/api/v1/search")
    def search_results():
        current_actor()
        include_rank = request.args.get("include_rank") == "true"
        return jsonify(compatible_answer_read(
            lambda projection: typed_search(request.args, projection, include_rank=include_rank),
        )), {
            "Cache-Control": "private, no-store",
        }

    @app.get("/api/v1/search/<reference>")
    def search_result(reference):
        actor = current_actor()
        return jsonify(compatible_answer_read(lambda projection: typed_search_detail(actor, reference, projection))), {
            "Cache-Control": "private, no-store",
        }

    @app.get("/api/v1/tasks/suggestions")
    def task_suggestions():
        current_actor()
        args = request.args
        search = text(args, "q", maximum=160)
        project = project_scope(args)
        kind = text(args, "type", optional=True, maximum=9)
        if kind not in (None, "all", "knowledge"):
            raise RequestError("Choose all or knowledge suggestions, or omit type for tickets.")
        return {"items": query().task_suggestions(search, project=project, kind=kind) if len(search) >= 2 else []}

    @app.get("/api/v1/tags")
    def project_tags():
        current_actor()
        project = project_filter(request.args, use_default=True)
        labels = db().execute(
            """
            SELECT DISTINCT task_tags.tag FROM task_tags JOIN tasks ON tasks.id = task_tags.task_id
            WHERE tasks.project_prefix = ? ORDER BY task_tags.tag
            """, (project,),
        )
        return {"tags": [row["tag"] for row in labels]}

    @app.get("/api/v1/tasks/<number>")
    def task(number):
        actor = current_actor()

        def render(projection):
            # Each disclosure retry needs a new snapshot. Close it before authorization.
            tables = ("tasks", "events", "task_steps", "task_tags", "task_references", "task_sources",
                      "peer_asks", "task_goals", "goal_outcomes", "goal_outcome_work", "activity_deletions",
                      "project_ring1", "project_dri_removals", "knowledge_archive_state", "knowledge_recurring_stages")
            with tasks_storage.read_with_schema_cache(db(), preload=tables), profiles.visible_snapshot(db(), base):
                return detail(task_number(number), actor, answer_projection=projection)

        result = compatible_answer_read(render)
        if api_usage and result["task"]["record_kind"] == "knowledge":
            g.usage_lookup = "knowledge-open"
        return result

    invoke_attachment = attachment_routes.register_routes(
        app, db=db, current_actor=current_actor, task_number=task_number,
        can_edit=lambda connection, actor, task, project, *, allow_locked=False: (
            not knowledge_records.is_archived(connection, task["id"])
            and can_edit_shared_content(connection, actor, task, project, allow_locked=allow_locked)
        ),
        storage=attachment_storage, mount=urlsplit(base).path.rstrip("/"),
    )

    def create_owned_ticket(actor, data):
        return mutate(
            "add", actor, data, dri=actor["ledger_key"], title=data.get("title"),
            step=writing_text(data, "step"), brief=writing_text(data, "brief", optional=True),
            project=project_filter(data, use_default=True),
        )

    @app.post("/api/v1/tasks")
    def create_browser_ticket():
        actor = current_actor(write=True, required=True)
        data = json_body({"project", "title", "brief", "step", "origin", "origin_ticket", "request_key"}, writing=True)
        if not project_writer_in_scope(actor, project_filter(data, use_default=True)):
            raise RequestError("You do not have permission to create tickets in this project.", 403)
        return create_owned_ticket(actor, data)

    def relationship_ticket(connection, actor, task, project):
        knowledge = ledger.is_knowledge(task)
        editable = (not knowledge and projects.archived_at(connection, project) is None
                    and can_edit_shared_content(connection, actor, task, project))
        return relationships.Endpoint(project, task["id"], projects.row_reference(task), task["title"],
                                      "knowledge" if knowledge else "ticket", editable)

    def relationship_task(connection, actor, number):
        project = require_visible_task(connection, number)
        task = ledger.find_task(connection, number)
        if task is None:
            raise NotFound()
        if not ledger.is_knowledge(task) and (goal := goal_outcomes.read_for_ticket(connection, number, actor_key())):
            return relationship_goal(connection, actor, goal, task=task)
        return relationship_ticket(connection, actor, task, project)

    def relationship_goal(connection, actor, goal, *, task=None):
        project = goal["project"]
        require_visible_project(connection, project)
        number = goal["legacy_task_id"]
        if number is not None:
            if require_visible_task(connection, number) != project:
                raise NotFound()
            task = task if task is not None else ledger.get_task(connection, number)
        key = projects.row_reference(task) if task is not None else goal["goal_id"]
        principal = actor["ledger_key"] if actor is not None else None
        editable = (goal["state"] == "open" and not (task is not None and ledger.work_ticket_locked(task))
                    and projects.archived_at(connection, project) is None
                    and goal_outcomes.can_edit(connection, goal, principal))
        return relationships.Endpoint(project, number or goal["goal_id"], key, goal["title"], "goal", editable)

    def relationship_by_identity(connection, actor, identity):
        kind, identifier = identity.split(":", 1)
        if kind == "task":
            return relationship_task(connection, actor, int(identifier))
        goal = visible_outcome_goal(connection, actor_key(), identifier)
        return relationship_goal(connection, actor, goal)

    def relationship_target(connection, actor, value):
        if isinstance(value, str) and value.startswith("G-"):
            goal = visible_outcome_goal(connection, actor_key(), text({"target_id": value}, "target_id", maximum=64))
            return relationship_goal(connection, actor, goal)
        number = task_number(value) if isinstance(value, str) and "-" in value else integer(value, "target_id")
        return relationship_task(connection, actor, number)

    def relationship_detail(connection, actor, selected):
        items = []
        for row in relationships.rows(connection, selected.identity):
            identity = row["target"] if row["source"] == selected.identity else row["source"]
            try:
                other = relationship_by_identity(connection, actor, identity)
                require_same_ring(connection, selected.project, other.project)
            except (NotFound, RequestError):
                continue
            items.append(relationships.present(row, selected, other, base))
        peers = []
        if selected.record_kind == "ticket":
            for row in connection.execute(
                """SELECT task_id, source_task_id FROM peer_asks
                   WHERE task_id = ? OR source_task_id = ? ORDER BY task_id""", (selected.id, selected.id),
            ):
                child = row["task_id"] == selected.id
                try:
                    other = relationship_task(connection, actor, row["source_task_id"] if child else row["task_id"])
                    require_same_ring(connection, selected.project, other.project)
                except (NotFound, RequestError):
                    continue
                peers.append({"kind": "peer_request", "direction": "outgoing" if child else "incoming",
                              "target": other.public(base), "can_edit": False})
        return {"relationships": items, "can_add_relationships": selected.editable, "peer_relationships": peers,
                "can_create_follow_up": (selected.record_kind == "ticket" and project_writer_in_scope(actor, selected.project)
                                         and projects.archived_at(connection, selected.project) is None)}

    def existing_workflow_link(connection, source, target):
        if source.record_kind != "ticket" or target.record_kind != "ticket":
            return False
        if relationships.has_peer(connection, source.id, target.id):
            return True
        for a, b in ((source.id, target.id), (target.id, source.id)):
            task = ledger.get_task(connection, a)
            if task["state"] != "waiting":
                continue
            blocker = ledger.ticket_blocker(task) or ledger.event_context(task).get("ticket_change_wait", {}).get("source_id")
            if isinstance(blocker, str):
                try:
                    blocker = projects.resolve(connection, blocker)
                except LookupError:
                    continue
            if blocker == b:
                return True
        return False

    duplicate_relationship = "A relationship already exists between these records. Edit or remove it first."

    def save_relationship(actor, data, *, number=None, goal_id=None, remove=False):
        if actor_key() is None:
            raise RequestError("Sign in to save a relationship.", 401)
        kind = None if remove else text(data, "kind", maximum=16)
        if not remove and kind not in relationships.KINDS:
            raise RequestError("Choose one of " + ", ".join(relationships.KINDS) + ".")
        if remove and "relationship_id" not in data:
            raise RequestError("Provide relationship_id to remove a relationship.")
        relationship_id = integer(data["relationship_id"], "relationship_id") if "relationship_id" in data else None
        if relationship_id is None and "target_id" not in data:
            raise RequestError("Provide target_id to add a relationship.")
        try:
            with tasks_storage.write(db()) as connection:
                if goal_id is None:
                    source = relationship_task(connection, actor, number)
                else:
                    goal = visible_outcome_goal(connection, actor_key(), goal_id, writing=True)
                    source = relationship_goal(connection, actor, goal)
                require_active_project(connection, source.project)
                if isinstance(source.id, int):
                    require_ticket_editable(ledger.get_task(connection, source.id))
                if not source.editable:
                    raise RequestError("You do not have permission to edit relationships on this record.", 403)
                previous = None
                if relationship_id is not None:
                    previous = relationships.by_id(connection, relationship_id, source.identity)
                    if previous is None:
                        raise NotFound()
                    original = relationship_by_identity(connection, actor, previous["target"])
                    require_same_ring(connection, source.project, original.project)
                target = (relationship_target(connection, actor, data["target_id"])
                          if "target_id" in data else original)
                require_same_ring(connection, source.project, target.project)
                if source.identity == target.identity:
                    raise RequestError("Choose a different record for the relationship.")
                if kind == "part_of" and relationships.creates_cycle(connection, source.identity, target.identity):
                    raise RequestError("Part of cannot create a cycle.", 409)
                if remove:
                    connection.execute("DELETE FROM task_relationships WHERE id = ?", (relationship_id,))
                    row, changed = previous, True
                elif previous is None:
                    row = relationships.add(connection, source.identity, target.identity, kind)
                    if row is None:
                        raise RequestError(duplicate_relationship, 409)
                    changed = True
                else:
                    changed = (previous["target"], previous["kind"]) != (target.identity, kind)
                    row = relationships.edit(connection, relationship_id, target.identity, kind) if changed else previous
                if changed:
                    audit.record(connection, scope="private", actor=actor["ledger_key"],
                                 operation="remove" if remove else "add" if previous is None else "edit", record_type="relationship",
                                 record_id=str(row["id"]), at=ledger.timestamp())
                    affected = {source.project, target.project}
                    if previous is not None:
                        affected.add(original.project)
                    for project in sorted(affected):
                        ledger.bump_revision(connection, project)
                if remove:
                    return {"relationship_id": relationship_id, "receipt": f"Removed relationship {relationship_id}."}
                result = {"relationship": relationships.present(row, source, target, base), "changed": changed}
                if (previous is None or previous["target"] != target.identity) and existing_workflow_link(connection, source, target):
                    result["relationship_advisory"] = (
                        f"{target.key} already has a wait or peer request with this ticket. The manual link is separate."
                    )
                return result
        except Exception as error:
            if tasks_storage.violates_constraint(error, "task_relationships_pair"):
                raise RequestError(duplicate_relationship, 409) from error
            raise

    @app.post("/api/v1/tasks/<number>/relationships")
    @app.post("/api/v1/goals/<goal_id>/relationships")
    def write_relationship(number=None, goal_id=None):
        actor = current_actor(write=True, required=True)
        data = json_body(relationships.FIELDS, writing=True)
        return save_relationship(actor, data, number=task_number(number) if number is not None else None,
                                 goal_id=goal_id)

    @app.post("/api/v1/tasks/<number>/relationships/remove")
    @app.post("/api/v1/goals/<goal_id>/relationships/remove")
    def remove_relationship(number=None, goal_id=None):
        actor = current_actor(write=True, required=True)
        return save_relationship(actor, json_body({"relationship_id"}, writing=True), remove=True,
                                 number=task_number(number) if number is not None else None, goal_id=goal_id)

    def editable_links(connection, task, excluded):
        number = task["id"]
        projection = decision_edits.AnswerProjection(connection)
        history = projection.events(list(ledger.activity(connection, number)), disclose=False)
        return ledger.task_links(
            connection, projection.task(task, disclose=False), ledger.checklist_rows(connection, number),
            base + "/", history, principal=actor_key(), excluded=excluded,
        )

    def visible_sources(connection, task):
        _, sources = editable_links(connection, task, ledger.link_exclusions(connection, task["id"]))
        links = [{"url": source.url, "source": source} for source in sources]
        return [item["source"] for item in visible_record_links(connection, links)]

    def save_reference(actor, number, data):
        watch = data.get("watch")
        if "watch" in data:
            if not isinstance(watch, dict) or not watch:
                raise RequestError("Provide a JSON object with the watch criteria.")
            if data.keys() & {"release_condition", "release_action", "contains_change"}:
                raise RequestError("Choose one watch format.")
        contains = str(data.get("contains_change", False)).lower()
        if contains not in ("true", "false"):
            raise RequestError("contains_change must be true or false.")
        return mutate(
            "link-reference", actor, {}, id=number, project_extensions=project_extensions, watch=watch,
            release_condition=text(data, "release_condition", optional=True, maximum=16),
            release_action=text(data, "release_action", optional=True, maximum=16), contains_change=contains == "true",
            label=text(data, "label", maximum=ledger.SOURCE_LABEL_LIMIT),
            url=text(data, "url", maximum=ledger.SOURCE_URL_LIMIT),
            icon=text(data, "icon", optional=True, maximum=max(map(len, source_icons.ICONS))),
            duplicate_reason=text(data, "duplicate_reason", optional=True), visible_sources=visible_sources,
        )

    @app.post("/api/v1/tasks/<number>/references")
    def ticket_reference(number):
        actor = current_actor(write=True, required=True)
        data = json_body({"label", "url", "icon", "duplicate_reason", "watch"}, writing=True)
        return save_reference(actor, task_number(number), data)

    def remove_ticket_link(actor, number, data):
        key = text(data, "removal_key", maximum=64)
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise RequestError("Use the removal key from the current ticket detail.")
        with tasks_storage.write(db()) as connection:
            project = require_visible_task(connection, number)
            task = ledger.get_task(connection, number)
            require_ticket_editable(task)
            require_editable_archive_state(connection, number)
            if not can_edit_shared_content(connection, actor, task, project):
                raise RequestError("You do not have permission to edit this ticket.", 403)
            try:
                excluded = watches.require_links(connection, number)
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            revision = ledger.link_removal_revision(connection, number)
            related, sources = editable_links(connection, task, excluded)
            for kind, items in (("source", sources), ("related", ledger.listed_related(related, excluded))):
                for selected in items:
                    if ledger.link_removal_key(number, revision, kind, selected) != key:
                        continue
                    if kind == "related":
                        require_visible_task(connection, selected["id"])
                    elif blocker := ledger.source_removal_blocker(task, selected):
                        raise RequestError(blocker, 409)
                    try:
                        ledger.remove_ticket_link(connection, task, kind, selected, actor["ledger_key"])
                    except watches.SuppressionError as error:
                        raise RequestError(str(error), 409) from error
                    ledger.bump_revision(connection, project)
                    return {"receipt": "Ticket link removed.", "removed": True}
            raise RequestError("This link selection changed. Refresh the ticket and select it again.", 409)

    @app.post("/api/v1/tasks/<number>/link-removals")
    def ticket_link_removal(number):
        actor = current_actor("human", write=True, required=True)
        return remove_ticket_link(actor, task_number(number), json_body({"removal_key"}, writing=True))

    @app.post("/api/v1/tasks/<number>/ownership")
    def task_ownership(number):
        actor = current_actor(write=True)
        data = json_body({"action", "owner", "reason", *OWNERSHIP_CONDITIONS, *TRANSITION_OVERRIDE_FIELDS}, writing=True)
        return change_ownership(actor, task_number(number), data)

    @app.post("/api/v1/tasks/<number>/transition")
    def task_transition(number):
        actor = current_actor(write=True, required=True)
        data = json_body({
            "blocker_event", "blocked_action",
            "transition", "note", "on", "blocked_by", "blocked_by_step", "blocked_by_step_label", "prerequisite_ticket",
            "automation", "attention_request_id", "feedback_prompt_id", "details", "review_wait",
            "recheck_at", "recheck_local", "recheck_time_zone",
            "steps", "started", "checked", "eta", "clear_eta", "review_after", "defer_until", "defer_minutes", "standing_pass",
            "feature_deferred", "label", "url", "force_delivery",
            "verification_attempt", "verification_revision", "verified_by", "remaining", "wait_attempt_id", "confirm_long_park",
            *TRANSITION_OVERRIDE_FIELDS,
        }, writing=True)
        if text(data, "transition", maximum=30) not in ledger.PROJECT_WRITER_TRANSITIONS:
            raise RequestError("Choose an ordinary task transition.")
        return advance(actor, data, task_number(number))

    @app.post("/api/v1/tasks/<number>/peer-ask")
    def task_peer_ask(number):
        actor = current_actor(write=True, required=True)
        data = json_body({"recipient", "title", "note", "force_delivery", "label", "url", "prerequisite_ticket"}, writing=True)
        return change_peer_ask(actor, {**data, "transition": "create"}, task_number(number))

    @app.post("/api/v1/tasks/<number>/wait-cycle-escalation")
    def task_wait_cycle_escalation(number):
        actor = current_actor(write=True, required=True)
        data = json_body({"prerequisite_ticket", "source_event", "note", "force_delivery"}, writing=True)
        return escalate_wait_cycle(actor, task_number(number), data)

    @app.post("/api/v1/tasks/<number>/needs-you")
    def task_needs_you(number):
        actor = current_actor(write=True, required=True)
        data = json_body({"kind", "audience", "note", "on", "tags", "options", "selection_mode", "reason", "recipient", "request_key", "priority",
                          *TRANSITION_OVERRIDE_FIELDS}, writing=True)
        kind = data.pop("kind", None)
        audience = data.pop("audience", "person")
        if audience == "team":
            if "options" in data:
                data["options"] = json.dumps(data["options"])
            return raise_team_ask(actor, task_number(number), kind, data)
        if audience != "person":
            raise RequestError("Choose Person or Team for the request audience.")
        if kind == "decision" and data.keys() <= {"note", "on", "tags", "options", "selection_mode", "request_key", "priority",
                                                   "force_text", *TRANSITION_OVERRIDE_FIELDS}:
            if "options" in data:
                data["options"] = json.dumps(data["options"])
            return advance(actor, {**data, "transition": "assign-human"}, task_number(number))
        attention_fields = {"reason", "recipient", "request_key", "force_text", "tags", "priority"}
        if kind == "attention":
            attention_fields.update(("options", "selection_mode", *TRANSITION_OVERRIDE_FIELDS))
        if kind in ("attention", "fyi") and data.keys() <= attention_fields:
            if "options" in data:
                data["options"] = json.dumps(data["options"])
            return raise_attention(actor, task_number(number), {**data, "intent": "ask" if kind == "attention" else "fyi"})
        raise RequestError("Choose a Decision or attention request and send its documented fields.")

    @app.post("/api/v1/tasks/<number>/request-question")
    def task_request_question(number):
        actor = current_actor(write=True, required=True)
        data = json_body({"request_id", "wait_event", "recipient", "note", "details", "tags", "options", "selection_mode",
                          "priority", "url", "label", *TRANSITION_OVERRIDE_FIELDS},
                         writing=True)
        if "options" in data:
            data["options"] = json.dumps(data["options"])
        return escalate_request_to_question(actor, task_number(number), data)

    @app.post("/api/v1/tasks/<number>/closure")
    def task_closure(number):
        actor = current_actor(write=True)
        data = json_body({"reason", "related", "verified_by", "remaining", *TRANSITION_OVERRIDE_FIELDS}, writing=True)
        return close_ticket(actor, task_number(number), data)

    @app.post("/api/v1/tasks/<number>/confirm-blocker")
    def task_confirm_blocker(number):
        actor = current_actor(write=True)
        data = json_body({"wait_event", "blocker_event", "note", "label", "url", *TRANSITION_OVERRIDE_FIELDS}, writing=True)
        return confirm_blocker(
            actor, task_number(number), integer(data.get("wait_event"), "wait_event"),
            writing_text(data, "note"), one_link(data), transition_force_reason(data),
            blocker_event=integer(data["blocker_event"], "blocker_event") if "blocker_event" in data else None,
        )

    @app.post("/api/v1/tasks/<number>/details")
    def task_details_edit(number):
        actor = current_actor(write=True)
        data = json_body({"title", "brief", "clear_brief", "reason", *TRANSITION_OVERRIDE_FIELDS}, writing=True)
        return edit_ticket(actor, task_number(number), data)

    @app.route("/api/v1/tasks/<number>/ticket-fields", methods=("GET", "PUT"))
    def task_field_value(number):
        write = request.method == "PUT"
        actor = current_actor(required=True, write=write)
        number = task_number(number)
        if write:
            data = json_body({"field", "method", "value", "coverage", "currency", "basis", "url", "label"})
            return set_ticket_field(actor, number, data)
        event = integer(request.args.get("event"), "event ID")
        values = ticket_fields.visible_values(db(), ticket_fields.saved_values(db(), number, event_id=event))
        if not values:
            raise NotFound()
        value, = values.values()
        require_visible_project(db(), value["project"])
        return {**value, "links": query().links(value["links"])}

    @app.post("/api/v1/tasks/<number>/project")
    def task_project_move(number):
        actor = current_actor(write=True, required=True)
        return move_ticket(actor, number, json_body({"project"}))

    @app.post("/api/v1/tasks/<number>/checklist")
    def task_checklist_edit(number):
        actor = current_actor(write=True)
        return edit_ticket_checklist(actor, task_number(number), json_body({"action", "position", "label"}))

    def change_tag(actor, number, data):
        action = text(data, "action", maximum=6)
        if action not in ("add", "remove"):
            raise RequestError("Choose add or remove.")
        return mutate("tag", actor, {}, id=number, tag=tag_filter(data, optional=False), tag_action=action)

    @app.post("/api/v1/tasks/<number>/tags")
    def task_tag(number):
        actor = current_actor(write=True)
        data = json_body({"tag", "action"})
        return change_tag(actor, task_number(number), data)

    @app.put("/api/v1/tasks/<number>/reminder")
    def task_reminder(number):
        actor = current_actor(write=True)
        data = json_body({"date", "at", "time_zone", "confirm_long_park", *TRANSITION_OVERRIDE_FIELDS}, writing=True)
        fields = data.keys() - TRANSITION_OVERRIDE_FIELDS - {"force_text", "confirm_long_park"}
        if fields == {"at", "time_zone"}:
            day, instant = None, local_defer_time(data)
        elif fields == {"date"}:
            day, instant = reminder_date(data), None
        else:
            raise RequestError("Provide a reminder date or a local defer time and time zone.")
        return mutate("remind", actor, data, id=task_number(number), note="", review_after=day, defer_until=instant,
                      confirm_long_park=park_confirmation(data, "remind"))

    @app.put("/api/v1/tasks/<number>/rollout")
    def task_rollout(number):
        actor = current_actor(write=True, required=True)
        fields = {*rollouts.FIELDS, "at", "time_zone", "url", "label", "expected_event"}
        return set_rollout_status(actor, task_number(number), json_body(fields, writing=True))

    def park_confirmation(data, command):
        if "confirm_long_park" not in data:
            return False
        if command not in ("park", "remind"):
            raise RequestError("Confirm a longer Park with Park or Remind.")
        confirmed = str(data["confirm_long_park"]).lower()
        if confirmed not in ("true", "false"):
            raise RequestError("confirm_long_park must be true or false.")
        return confirmed == "true"

    def parking_fields(data, command):
        reviewed_event = integer(data["reviewed_event"], "reviewed_event") if "reviewed_event" in data else None
        if reviewed_event is not None and command != "park":
            raise RequestError("Record a reviewed dependency event with Park.")
        feature_deferred = str(data.get("feature_deferred", "false")).lower()
        if feature_deferred not in ("true", "false"):
            raise RequestError("feature_deferred must be true or false.")
        if command != "park" and feature_deferred == "true":
            raise RequestError("Record a feature deferral when parking a ticket.")
        review = text(data, "review_after", optional=True, maximum=10)
        if review:
            try:
                review = date.fromisoformat(review).isoformat()
            except ValueError as error:
                raise RequestError("Use a YYYY-MM-DD review date.") from error
        defer_until = text(data, "defer_until", optional=True, maximum=25)
        if defer_until is not None and command not in ("park", "remind"):
            raise RequestError("Use Park or Remind to defer a task until an exact time.")
        return {
            "review_after": review, "defer_until": defer_until, "feature_deferred": feature_deferred == "true",
            "reviewed_event": reviewed_event, "confirm_long_park": park_confirmation(data, command),
        }

    @app.post("/api/v1/tasks/<number>/parking")
    def task_parking(number):
        actor = current_actor(write=True)
        data = json_body({"note", "review_after", "at", "time_zone",
                          "confirm_long_park", *TRANSITION_OVERRIDE_FIELDS}, writing=True)
        if "at" in data or "time_zone" in data:
            data["defer_until"] = local_defer_time(data)
        return mutate("park", actor, data, id=task_number(number), note=writing_text(data, "note"),
                      keep_park_links=True, **parking_fields(data, "park"))

    @app.post("/api/v1/tasks/<number>/recurrence")
    def task_recurrence(number):
        actor = current_actor(write=True)
        data = json_body(
            {"change", "cadence_hours", "next_at", "review_time", "note", "details", "url", "label",
             "review_ready_event_id"}, writing=True,
        )
        return change_ticket_recurrence(actor, task_number(number), data)

    def stage_knowledge(actor, source, entry, data):
        try:
            with tasks_storage.write(db()) as connection:
                source, entry = task_number(source), task_number(entry)
                source_project = require_visible_task(connection, source)
                entry_project = require_visible_task(connection, entry)
                require_same_ring(connection, entry_project, source_project)
                require_active_project(connection, entry_project)
                if source_project != entry_project:
                    require_active_project(connection, source_project)
                return knowledge_records.stage(
                    connection, entry, source, actor["ledger_key"],
                    text(data, "brief", optional=True, maximum=None),
                    integer(data["source_event"], "source_event") if "source_event" in data else None,
                    integer(data["review_event"], "review_event") if "review_event" in data else None,
                    force_text=force_text(data),
                )
        except (RequestError, ledger.TextLengthConfirmationRequired):
            raise
        except PermissionError as error:
            raise RequestError(str(error), 403) from error
        except ValueError as error:
            raise RequestError(str(error), 409) from error

    def review_knowledge_stage(actor, data, action):
        key = actor["ledger_key"] if actor is not None else None
        stage_id = integer(data["staged_event"], "staged_event")
        writing = action != "knowledge-stage-review"
        revision = integer(data.get("entry_revision"), "entry_revision") if writing else None
        note = writing_text(data, "note", optional=True) if action == "knowledge-stage-acknowledge" else None
        transaction = tasks_storage.write if writing else tasks_storage.read
        try:
            with transaction(db()) as connection:
                number = task_number(data["id"])
                stage = knowledge_records.exact_stage(connection, number, stage_id)
                withdrawal = (knowledge_records.stage_withdrawal(connection, number, stage_id)
                              if stage is None and action == "knowledge-stage-withdraw" else None)
                target = stage if stage is not None else withdrawal
                if target is None:
                    if action == "knowledge-stage-withdraw":
                        raise RequestError("This proposal is no longer available. Refresh the Knowledge entry.", 404)
                    raise NotFound()
                source_project = require_visible_task(connection, target["source_id"])
                entry = knowledge_records.maintained(connection, number)
                entry_project = projects.row_project(entry)
                require_same_ring(connection, entry_project, source_project)
                if writing:
                    require_active_project(connection, entry_project)
                    if source_project != entry_project:
                        require_active_project(connection, source_project)
                if action == "knowledge-stage-withdraw":
                    return knowledge_records.withdraw_stage(connection, entry, stage, withdrawal, key, stage_id,
                                                            revision, base)
                if action == "knowledge-stage-acknowledge":
                    return knowledge_records.acknowledge_stage(connection, entry, stage, key, revision, note, base)
                writer = project_writer_in_scope(actor, entry_project)
                if action == "knowledge-stage-reconcile":
                    return knowledge_records.reconcile_stage(connection, entry, stage, key, revision, base, writer=writer)
                shared_read = (request.endpoint == "knowledge_proposal" and portal_reader
                               and not ring1.private(connection, entry_project)
                               and not ring1.private(connection, source_project))
                return knowledge_records.stage_review(connection, entry, stage, key, writer=writer,
                                                      shared_read=shared_read)
        except RequestError:
            raise
        except PermissionError as error:
            raise RequestError(str(error), 403) from error
        except ValueError as error:
            raise RequestError(str(error), 409) from error

    @app.post("/api/v1/tasks/<number>/knowledge-stage")
    def task_knowledge_stage(number):
        actor = current_actor(write=True, required=True)
        data = json_body({"entry", "brief", "source_event", "review_event"}, writing=True)
        return stage_knowledge(actor, number, data.get("entry"), data)

    @app.post("/api/v1/tasks/<number>/knowledge-stages/<event>/withdraw")
    def task_knowledge_stage_withdraw(number, event):
        actor = current_actor(write=True, required=True)
        data = json_body({"entry_revision"}, writing=True)
        return review_knowledge_stage(actor, {**data, "id": number, "staged_event": event},
                                      "knowledge-stage-withdraw")

    @app.get("/api/v1/tasks/<number>/activity")
    def task_activity(number):
        actor = current_actor()
        view = request.args.get("view")
        task_id = task_number(number)
        maintained = knowledge_records.is_maintained(db(), ledger.get_task(db(), task_id))
        public_reader = actor is None and portal_reader
        public_knowledge = public_reader and maintained

        def render(projection):
            result = query().ticket_activity(
                task_id, actor["ledger_key"] if actor else None,
                public_knowledge=public_knowledge,
                progression=view == "progression", brief_changes=view == "brief-history",
                answer_projection=projection, **page_args(request.args),
            )
            if maintained or public_reader:
                for item in result["items"]:
                    scope_record_activity(db(), item, public_reader=public_reader)
            return result

        return render(None) if public_knowledge else compatible_answer_read(render)

    @app.get("/api/v1/tasks/<number>/history/<event>")
    def task_history(number, event):
        actor = current_actor()
        task_id = task_number(number)
        task = ledger.find_task(db(), task_id)
        if task is None:
            raise RequestError("Ticket not found.", 404)
        public_knowledge = actor is None and portal_reader and knowledge_records.is_maintained(db(), task)

        def render(projection):
            event_id = integer(event, "event ID")
            with tasks_storage.read(db()) as connection:
                if actor is None and not portal_reader and knowledge_records.is_maintained(connection, task):
                    current_actor(required=True)
                result = history.version(connection, task, event_id,
                                         brief_changes=request.args.get("view") == "brief-history",
                                         answer_projection=projection, public_knowledge=public_knowledge,
                                         public_reader=actor is None and portal_reader, principal=actor_key())
                if result is None:
                    raise RequestError("Activity event not found on this ticket.", 404)
                entry = result["event"]
                if entry["actor"]:
                    entry["actor_profile"] = profiles.visible_by_keys(connection, [entry["actor"]], base).get(entry["actor"])
            return result

        return render(None) if public_knowledge else compatible_answer_read(render)

    def delete_activity(actor, number, event_id):
        key = actor["ledger_key"]
        with tasks_storage.write(db()) as connection:
            project = require_visible_task(connection, number)
            task = ledger.get_task(connection, number)
            event = connection.execute(
                "SELECT actor FROM events WHERE task_id = ? AND id = ?", (number, event_id),
            ).fetchone()
            if event is None:
                raise NotFound()
            if not (ledger.may_tag(connection, task, key) or (
                event["actor"] == key and can_edit_shared_content(connection, actor, task, project, allow_locked=True)
            )):
                raise RequestError("Only the Activity author with edit access, ticket owner or project manager can remove Activity.", 403)
            if not activity_deletions.contains(connection, event_id):
                require_editable_archive_state(connection, number)
                if task["state"] == "done":
                    raise RequestError("Reopen this ticket before removing Activity.", 409)
                activity_deletions.delete(connection, event_id, key, ledger.timestamp())
                ledger.bump_revision(connection, project)
        return {"receipt": f"{projects.row_reference(task)} · Activity deleted", "event_id": event_id,
                "action": "deleted"}

    @app.post("/api/v1/tasks/<number>/activity/<event>/delete")
    def task_activity_delete(number, event):
        actor = current_actor(write=True, required=True)
        return delete_activity(actor, task_number(number), integer(event, "Activity ID"))

    def record_activity(actor, number, data):
        from tasks_ready_measurement import activity_measurements

        fields = activity_text(data, "log", auto_headline=True)
        try:
            measurements = activity_measurements(fields.get("details"))
        except ValueError as error:
            raise RequestError(str(error)) from error
        if measurements is not None and number != watcher_task_id(db()):
            raise RequestError("Use the configured watcher measurement ticket.", 403)
        if "human_request" in data:
            if measurements is not None or data.keys() & {"response_ref", "disposition"}:
                raise RequestError("Record a human request separately from other log actions.")
            fields["human_request"] = text(data, "human_request", maximum=160)
        if "response_ref" in data or "disposition" in data:
            fields.update(response_ref=text(data, "response_ref", maximum=40),
                          disposition=text(data, "disposition", maximum=12),
                          acknowledge_response=done_evidence.acknowledge)
        return mutate("log", actor, data, id=number, watcher_measurements=measurements,
                      peer_content_action="record-activity" if measurements is None else None, **fields)

    def record_ticket_decision(actor, number, data):
        fields = activity_text(data, "log")
        if not fields.get("details"):
            raise RequestError("Explain why you made the decision and what changes next.")
        return mutate("log", actor, data, id=number, decision=True, **fields)

    def backfill_activity(actor, number, data):
        key = actor_key()
        if key is None or actor["kind"] != "agent":
            raise RequestError("Record historical Activity with a signed agent connection.", 403)
        kind = text(data, "kind", maximum=10)
        if kind not in ("activity", "checkpoint"):
            raise RequestError("Choose activity or checkpoint for the historical entry.")
        try:
            occurrence = historical_activity.parse_occurrence(text(data, "occurred_at", maximum=35))
        except ValueError as error:
            raise RequestError(str(error)) from error
        if occurrence >= datetime.now(timezone.utc):
            raise RequestError("Choose an occurrence time in the past.")
        source_url = text(data, "source_url", maximum=2000)
        source = {"url": one_link({"url": source_url})[0][1]}
        if author := text(data, "source_author", optional=True, maximum=160):
            source["author"] = author
        request_key = text(data, "request_key", maximum=160)
        fields = activity_text(data, "log")
        links = one_link(data)
        with tasks_storage.write(db()) as connection:
            project = require_visible_task(connection, number)
            task = ledger.get_task(connection, number)
            if ledger.is_knowledge(task) and not can_write_knowledge(connection, actor, project):
                raise RequestError("You need project write access to update Knowledge Activity.", 403)
            require_editable_archive_state(connection, number)
            for url in (source_url, *(url for _, url in links)):
                if related := internal_link_project(connection, url):
                    require_visible_project(connection, related)
                    require_same_ring(connection, project, related)
            event_time = ledger.event_time_sql("at", trim_fractional_zeros=True)
            occurs = occurrence.isoformat().removesuffix("+00:00")
            if "." in occurs:
                occurs = occurs.rstrip("0").rstrip(".")
            prior = connection.execute(f"""
                SELECT state FROM events WHERE task_id = ? AND {ledger.CURRENT_STATE_EVENT} AND {event_time} <= ?
                ORDER BY {event_time} DESC, id DESC LIMIT 1
            """, (number, occurs)).fetchone()
            now = datetime.now(timezone.utc)
            try:
                event, written, occurred, created = historical_activity.append(
                    connection, task, key, kind=kind, occurred_at=occurrence,
                    written_at=now.isoformat().replace("+00:00", "Z"), state=prior["state"] if prior else "",
                    note=fields["note"], details=fields.get("details"), links=links, source=source, key=request_key,
                    guard=lambda: require_ticket_editable(task),
                )
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            if created:
                ledger.bump_revision(connection, project)
        label = "Checkpoint" if kind == "checkpoint" else "Activity"
        return {"receipt": f"{projects.row_reference(task)} · Historical {label}", "event_id": event,
                "backfill": True, "occurred_at": occurred, "written_at": written, "source": source}

    def record_ticket_checkpoint(actor, number, data):
        fields = activity_text({"details": "", **data}, "log")
        if "wait_review_key" not in data:
            return mutate("log", actor, data, id=number, checkpoint=True,
                          peer_content_action="record-checkpoint", **fields)
        key = text(data, "wait_review_key", maximum=80)

        def check_wait_review(connection):
            task = ledger.get_work_task(connection, number)
            if task["dri"] != actor["ledger_key"]:
                raise RequestError("Only the ticket owner can record the wait review.", 403)
            candidates = query(connection).wait_review_candidates(
                actor["ledger_key"], projects.row_project(task), ticket=number, include_reviewed=True,
            )
            if not any(candidate["cue_key"] == key for candidate in candidates):
                raise RequestError("This wait or its prerequisite has changed. Review the current ticket.", 409)

        return mutate("log", actor, data, id=number, checkpoint=True, guard=check_wait_review,
                      wait_review_key=key, **fields)

    @app.post("/api/v1/tasks/<number>/activity/decision")
    def ticket_decision_add(number):
        actor = current_actor(write=True)
        data = json_body({"note", "details", "label", "url"})
        return record_ticket_decision(actor, task_number(number), data)

    @app.post("/api/v1/tasks/<number>/activity")
    def task_activity_add(number):
        actor = current_actor(write=True)
        data = json_body({"note", "details", "label", "url", "response_ref", "disposition", "human_request",
                          *TRANSITION_OVERRIDE_FIELDS})
        return record_activity(actor, task_number(number), data)

    @app.post("/api/v1/tasks/<number>/activity/checkpoint")
    def task_checkpoint_add(number):
        actor = current_actor(write=True, required=True)
        data = json_body({"note", "details", "label", "url", *TRANSITION_OVERRIDE_FIELDS}, writing=True)
        return record_ticket_checkpoint(actor, task_number(number), data)

    @app.get("/api/v1/activity")
    def activity():
        current_actor()
        args = request.args
        feed = text(args, "detail", optional=True, maximum=20)
        if feed not in (None, "all", "outcomes", "reports"):
            raise RequestError("Choose compact, full, or report activity.")
        action = text(args, "action", optional=True, maximum=40)
        actor = text(args, "actor", optional=True, maximum=160)
        project = project_scope(args)
        group = dri_group(args, project, actor)
        if api_usage and action in {"decision", "decide"}:
            g.usage_lookup = "decision-lookup"
        if action == "wake":
            current_actor(required=not portal_reader)
            if args.get("wake_status") == "all":
                before = text(args, "before", optional=True, maximum=1800)
                limit = integer(args.get("limit", 20), "limit", maximum=100)
                try:
                    with tasks_storage.read(db()) as connection:
                        return tasks_wake_history.listing(
                            connection, project, actor, before=before, limit=limit, principal=actor_key(),
                            dri_group=group,
                            hide_requests=args.get("hide_requests") == "true",
                        )
                except ValueError as error:
                    raise RequestError(str(error)) from error
            if args.get("wake_status") == "goals":
                before = text(args, "before", optional=True, maximum=560)
                limit = integer(args.get("limit", 20), "limit", maximum=100)
                try:
                    with tasks_storage.read(db()) as connection:
                        return tasks_goal_wake_receipts.listing(
                            connection, project, actor, before=before, limit=limit, principal=actor_key(),
                            dri_group=group,
                        )
                except ValueError as error:
                    raise RequestError(str(error)) from error
            with tasks_storage.read(db()) as connection:
                return notification_log.listing(
                    connection, project, actor, "all", "wake", principal=actor_key(), dri_group=group,
                    include_triggers=True, hide_requests=args.get("hide_requests") == "true",
                    pending_wakes=args.get("wake_status") == "pending", **page_args(args),
                )
        return compatible_answer_read(lambda projection: query().events(
            feed=feed, actor=actor, action=action, project=project, dri_group=group,
            hide_requests=args.get("hide_requests") == "true", answer_projection=projection,
            omit_deleted=args.get("omit_deleted") == "true",
            include_remaining_count=args.get("remaining_count") == "true", **page_args(args),
        ))

    def read_activity_event(event_id, answer_projection):
        results = query().events(event_id=event_id, limit=1, answer_projection=answer_projection)["items"]
        if not results:
            raise RequestError("Activity event not found.", 404)
        item = results[0]
        if not local_readonly:
            scope_record_activity(db(), item, public_reader=portal_reader and g.get("actor") is None)
        return item

    @app.get("/api/v1/activity/<int:number>")
    def event(number):
        current_actor()
        event_id = integer(number, "event ID")
        return compatible_answer_read(lambda projection: read_activity_event(event_id, projection))

    if local_readonly:
        @app.get("/api/v1/local-evidence/<int:event_id>/<int:link_index>")
        def local_evidence(event_id, link_index):
            if (request.host != parsed_url.netloc or request.remote_addr not in (LOCAL_ADDRESS, "::1")
                    or request.headers.get("Origin") not in (None, origin)
                    or request.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none")
                    or event_id > 2**63 - 1):
                raise NotFound()
            event_row = db().execute(
                f"SELECT task_id, links FROM events WHERE id = ? AND {activity_deletions.visible_sql(db())}",
                (event_id,),
            ).fetchone()
            if event_row is not None:
                require_visible_task(db(), event_row["task_id"])
            links = json.loads(event_row["links"]) if event_row is not None else []
            if link_index >= len(links):
                raise NotFound()
            image = read_image(links[link_index][1])
            if image is None:
                raise NotFound()
            contents, mime_type = image
            return Response(contents, mimetype=mime_type, headers={"Cross-Origin-Resource-Policy": "same-origin"})

    @app.get("/api/v1/outcomes")
    def outcomes():
        current_actor()
        args = request.args
        return compatible_answer_read(lambda projection: query().events(
            outcomes=True, dri=text(args, "dri", optional=True, maximum=160), day=day_arg(args, "day"),
            actor=text(args, "actor", optional=True, maximum=160),
            project=project_scope(args), time_zone=time_zone_arg(args), newest_first=args.get("order") == "newest",
            answer_projection=projection, include_remaining_count=args.get("remaining_count") == "true",
            **page_args(args),
        ))

    @app.get("/api/v1/outcomes/days")
    def outcome_days():
        current_actor()
        args = request.args
        week_ending = day_arg(args, "week_ending")
        week_days = integer(args.get("week_days", 7), "week_days", maximum=31)
        if week_ending is not None and week_ending.toordinal() < week_days:
            raise RequestError(f"Provide a week_ending date with {week_days - 1} preceding days.")
        return query().outcome_days(
            actor=text(args, "actor", optional=True, maximum=160), dri=text(args, "dri", optional=True, maximum=160),
            before=day_arg(args, "before_day"), limit=integer(args.get("limit", 2), "limit", maximum=2),
            project=project_scope(args), time_zone=time_zone_arg(args), week_ending=week_ending, week_days=week_days,
        )

    @app.get("/api/v1/milestones")
    def milestones():
        current_actor()
        return compatible_answer_read(lambda projection: query().milestones(
            project=project_scope(request.args), answer_projection=projection, **page_args(request.args),
        ))

    def report_filters(args, actor, project):
        has_roster = project == projects.DEFAULT and project_roster is not None
        view = args.get("view", "all" if has_roster else "active")
        if view not in ("all", "active", "idle", "recent", "watching"):
            raise RequestError("Choose all assignees, open work, other assignees, recent reports and team DRIs, or Watching.")
        personal_owner = (actor["ledger_key"]
                          if actor and actor["kind"] == "human" and args.get("include_self") == "true"
                          else None)
        return has_roster, view, args.get("hide_requests") == "true", personal_owner

    def report_projection(args, actor, projection, *, summary):
        if summary:
            tables = ("tasks", "events", "peer_asks", "task_steps", "task_goals", "goal_outcomes",
                      "goal_outcome_work", "activity_deletions", "local_dris", "goal_recurring_review_imports",
                      "project_ring1", "project_dri_removals")
            with tasks_storage.read_with_schema_cache(db(), preload=tables), profiles.visible_snapshot(db(), base):
                return render_reports(args, actor, projection, summary=True)
        with tasks_storage.read_with_schema_cache(db()), profiles.visible_snapshot(db(), base):
            return render_reports(args, actor, projection, summary=False)

    def render_reports(args, actor, projection, *, summary):
        watching = args.get("view") == "watching"
        project = project_scope(args)
        has_roster, view, hide_requests, personal_owner = report_filters(args, actor, project)
        if summary and view == "recent":
            view = "all"
        before = text(args, "before", optional=True, maximum=162 if view == "all" or personal_owner or watching else 160)
        limit = integer(args.get("limit", 10), "limit", maximum=20)
        board = query()
        board.report_outcome_presence = summary and args.get("view") == "all" and args.get("outcome_presence") == "true"
        board.report_preview_limit = integer(args.get("preview_limit", 3), "preview_limit", maximum=10)
        if report_probe is not None and board.public_reader:
            board.report_timing = g.get("report_timing")
        if watching:
            result = board.watching_reports(
                actor["ledger_key"], project=project, before=before, limit=limit, hide_requests=hide_requests,
                summary=summary, answer_projection=projection,
            )
        else:
            result = board.reports(
                view=view, before=before, limit=limit, project=project,
                hide_requests=hide_requests, personal_owner=personal_owner, summary=summary,
                viewer=actor["ledger_key"] if actor else None, answer_projection=projection,
            )
            if has_roster:
                result["roster"] = True
        if summary and not watching:
            board.attach_report_updates(result["items"], project, hide_requests)
        if summary and project is not None and before is None and (viewer := actor_key()):
            result["other_project_request_count"] = board.open_notification_count(
                viewer, today=pacific_day(ledger.timestamp()), exclude_project=project,
            )
        return result

    @app.get("/api/v1/reports")
    def report_overview():
        args = request.args
        actor = current_actor(required=args.get("view") == "watching")
        if (report_probe is not None and portal_reader and actor is None and request.method == "GET"
                and "database" not in g):
            from taskboard_server.summary_sql import canonical
            if canonical(args):
                # Open before AnswerProjection can acquire the connection. Reuse on every retry.
                g.report_timing = report_probe.start(g.request_started_ns, args.get("project", "all"))
        result = compatible_answer_read(lambda projection: report_projection(
            args, actor, projection, summary=args.get("summary") == "true",
        ))
        return profiles.with_profile_directory(result) if args.get("profiles") == "by_id" else result

    def ongoing_history_owners(project):
        selections = request.args.getlist("history_owner")
        if not selections:
            return None
        owners = {prefix: set() for prefix in reporting_projects(g.get("actor"), project)}
        for selection in dict.fromkeys(selections):
            if selection.startswith("group:"):
                members = dri_group({"dri_group": selection.removeprefix("group:")}, project, None)
                for prefix, keys in members.items():
                    owners[prefix].update(keys)
            else:
                key = text({"history_owner": selection}, "history_owner", maximum=160)
                for keys in owners.values():
                    keys.add(key)
        return owners

    @app.get("/api/v1/reports/ongoing")
    def report_ongoing():
        actor = current_actor(required=not portal_reader)
        owner = actor["ledger_key"] if actor else None
        zone = time_zone_arg(request.args)

        def render(projection):
            # A completion between pages must not disappear from both open work and history.
            with tasks_storage.read_with_schema_cache(db()) as connection:
                project = project_scope(request.args)
                board = query(connection)
                items = []
                before = None
                while True:
                    page = board.tasks(
                        project=project, before=before, limit=100, exclude_goals=True, unfinished=True,
                        include_activity_marks=True, recent_activity=True, answer_projection=projection,
                        summary_personal_owner=owner if actor and actor["kind"] == "human" else None,
                    )
                    items.extend(page["items"])
                    before = page["next_cursor"]
                    if before is None:
                        break
                return {
                    "tasks": {"items": items, "next_cursor": None},
                    "goals": goal_listing(connection, project, actor_key(), projection),
                    "schedules": board.schedules(project, owner, team=True),
                    "outcomes": board.events(
                        outcomes=True, project=project, time_zone=zone, newest_first=True, limit=10,
                        dri_group=ongoing_history_owners(project),
                        answer_projection=projection,
                    ),
                    "server_now": ledger.timestamp(),
                }

        return compatible_answer_read(render)

    @app.route("/api/v1/reports/ongoing-trace", methods=["GET", "POST"])
    def report_ongoing_trace():
        if not trace or not trace.allowed(raft, parsed_url.netloc):
            raise NotFound()
        return trace.handle(origin)

    @app.post("/api/v1/reports/presence")
    def report_presence():
        if request.headers.get("Origin") != origin:
            raise RequestError("Send Summary presence from the board origin.", 403)
        actor = current_actor("human", required=True, write=True, sync_profile=False)
        if g.get("personal_agent_api"):
            raise RequestError("Sign in to Taskboard in the browser to report Summary presence.", 403)
        data = json_body({"view_id", "visit", "project", "scope", "leave"})
        try:
            view_id = str(UUID(text(data, "view_id", maximum=36)))
        except ValueError as error:
            raise RequestError("Provide a view ID UUID.") from error
        visit = integer(data.get("visit"), "visit", maximum=2**53 - 1)
        if "scope" not in data:
            text(data, "project", maximum=8)
        elif data["scope"] != "all" or "project" in data:
            raise RequestError("Choose one project or scope=all.")
        leave = data.get("leave", False)
        if type(leave) is not bool:
            raise RequestError("Send leave as true or false.")
        with tasks_storage.write(db()) as connection:
            project = project_scope(data, use_default=False)
            return reports_presence.update(connection, actor["ledger_key"], view_id, visit, project, leave=leave)

    @app.get("/api/v1/reports/watched-tickets")
    def report_watched_tickets():
        actor = current_actor(required=True)
        args = request.args
        return compatible_answer_read(lambda projection: query().watched_tickets(
            actor["ledger_key"], text(args, "owner", optional=True, maximum=160) or "",
            project_scope(args), hide_requests=args.get("hide_requests") == "true",
            answer_projection=projection, **page_args(args),
        ))

    def knowledge_page(actor, data, *, area=None, unfiled=False, active_only=False):
        scope = text(data, "scope", optional=True, maximum=8) or "board"
        if scope not in ("board", "assigned"):
            raise RequestError("Choose board or assigned Knowledge scope.")
        order = text(data, "order", optional=True, maximum=10)
        if order not in (None, "updated"):
            raise RequestError("Choose last-updated Knowledge ordering.")
        project = project_filter(data)
        entry = text(data, "entry", optional=True, maximum=28)
        source = text(data, "source", optional=True, maximum=28)
        key = actor["ledger_key"]
        if api_usage and (data.get("q") or entry or source):
            g.usage_lookup = "knowledge-lookup"
        return query().maintained_decisions(
            actor=key, project=project, maintenance_dri=key if scope == "assigned" else None,
            project_writer=lambda item_project: project_writer_in_scope(actor, item_project),
            updated_order=order == "updated", area=area, unfiled=unfiled,
            search=text(data, "q", optional=True, maximum=160),
            entry=task_number(entry) if entry else None,
            source_ticket=task_number(source) if source else None,
            active_only=active_only,
            **page_args(data),
        )

    def knowledge_entry_detail(response, actor):
        if not response["items"]:
            raise NotFound()
        item = response["items"][0]
        maintainer = item.get("maintenance_dri")
        if maintainer is not None:
            key = maintainer["id"]
            profile = profiles.visible_by_keys(db(), [key], base).get(key, {})
            maintainer["avatar_url"] = profile.get("avatar_url")
        if (actor_key() is not None or portal_reader) and not local_readonly:
            selected = relationship_task(db(), actor, item["id"])
            item.update(relationship_detail(db(), actor, selected))
        files = public_knowledge.active_attachments(db(), item["id"], attachment_storage, base)
        if actor is None or files:
            item["attachments"] = files
        return item

    @app.get("/api/v1/knowledge")
    def knowledge():
        actor = current_actor(required=not portal_reader)
        args = request.args
        area = text(args, "area", optional=True, maximum=240, strip=False)
        unfiled = args.get("unfiled")
        if unfiled not in (None, "true", "false"):
            raise RequestError("Use true or false for unfiled.")
        if area is not None and unfiled == "true":
            raise RequestError("Choose an area or unfiled Knowledge entries.")
        if actor is not None:
            response = knowledge_page(actor, args, area=area, unfiled=unfiled == "true")
        else:
            if args.get("scope") not in (None, "board"):
                raise RequestError("Sign in to view assigned entries.", 401)
            if args.get("order") not in (None, "", "updated"):
                raise RequestError("Choose last-updated Knowledge ordering.")
            entry = text(args, "entry", optional=True, maximum=28)
            source = text(args, "source", optional=True, maximum=28)
            response = query().public_knowledge(
                project=project_filter(args), entry=task_number(entry) if entry else None,
                source_ticket=task_number(source) if source else None,
                area=area, unfiled=unfiled == "true", updated_order=args.get("order") == "updated",
                search=text(args, "q", optional=True, maximum=160), **page_args(args),
            )
        if args.get("entry"):
            knowledge_entry_detail(response, actor)
        return jsonify(response), {"Cache-Control": "private, no-store"}

    def set_knowledge_archive(actor, identifier, data):
        archived = data.get("archived")
        if archived is True or archived == "true":
            archived = True
        elif archived is False or archived == "false":
            archived = False
        else:
            raise RequestError("Use true to archive or false to unarchive.")
        value = data.get("expected_revision")
        revision = 0 if str(value) == "0" else integer(value, "expected_revision")
        key = actor["ledger_key"]
        try:
            with tasks_storage.write(db()) as connection:
                number = task_number(identifier)
                require_active_project(connection, require_visible_task(connection, number))
                entry = knowledge_records.maintained(connection, number)
                return knowledge_records.set_archived(connection, entry, key, archived, revision)
        except PermissionError as error:
            raise RequestError(str(error), 403) from error
        except ValueError as error:
            raise RequestError(str(error), 409) from error

    @app.put("/api/v1/knowledge/<identifier>/archive")
    def knowledge_archive(identifier):
        actor = current_actor(write=True, required=True)
        return set_knowledge_archive(actor, identifier, json_body({"archived", "expected_revision"}))

    if not marketplace and not local_readonly:
        public_knowledge.register_routes(
            app, db=db, current_actor=current_actor, task_number=task_number,
            can_edit=can_edit_shared_content, json_body=json_body, text=text, bad_request=RequestError,
            storage=attachment_storage, base=base,
        )

    def assign_knowledge_dri(actor, identifier, dri):
        key = actor["ledger_key"]
        try:
            with tasks_storage.write(db()) as connection:
                number = task_number(identifier)
                require_active_project(connection, require_visible_task(connection, number))
                note = knowledge_records.maintained(connection, number)
                if not can_write_knowledge(connection, actor, projects.row_project(note)):
                    raise RequestError("You need project write access to assign a Knowledge DRI.", 403)
                if dri is not None:
                    dri = require_person(dri, task_id=number)
                return knowledge_records.set_maintenance_dri(connection, note, key, dri)
        except RequestError:
            raise
        except ValueError as error:
            raise RequestError(str(error), 409) from error

    @app.post("/api/v1/knowledge/<identifier>/maintenance-dri")
    def knowledge_maintenance_dri(identifier):
        actor = current_actor(write=True, required=True)
        data = json_body({"dri"})
        if "dri" not in data:
            raise RequestError("Provide a DRI key or null to clear the assignment.")
        return assign_knowledge_dri(actor, identifier, text(data, "dri", optional=True, maximum=160))

    def place_knowledge(actor, identifier, area, *, index):
        try:
            with tasks_storage.write(db()) as connection:
                note = knowledge_records.maintained(connection, task_number(identifier))
                require_active_project(connection, projects.row_project(note))
                writer = project_writer_in_scope(actor, projects.row_project(note))
                return knowledge_records.place(connection, note, actor["ledger_key"], area, index=index, writer=writer)
        except RequestError:
            raise
        except PermissionError as error:
            raise RequestError(str(error), 403) from error
        except ValueError as error:
            raise RequestError(str(error), 409) from error

    def reconcile_knowledge(actor, data):
        text(data, "project", maximum=8)
        project = project_filter(data)
        dri = text(data, "dri", optional=True, maximum=160)
        try:
            with tasks_storage.write(db()) as connection:
                require_visible_project(connection, project)
                require_active_project(connection, project)
                writer = can_write_knowledge(connection, actor, project)
                return knowledge_records.reconcile(connection, project, actor["ledger_key"], base,
                                                   dri=dri, writer=writer)
        except PermissionError as error:
            raise RequestError(str(error), 403) from error
        except ValueError as error:
            raise RequestError(str(error), 409) from error

    @app.post("/api/v1/knowledge/<identifier>/placement")
    def knowledge_placement(identifier):
        actor = current_actor(write=True, required=True)
        data = json_body({"area", "index"})
        index = data.get("index", False)
        if not isinstance(index, bool):
            raise RequestError("Use true or false for index.")
        return place_knowledge(actor, identifier, text(data, "area", maximum=240), index=index)

    @app.get("/api/v1/knowledge/graph")
    def global_knowledge_graph():
        actor = current_actor(required=not portal_reader)
        args = request.args
        project = project_filter(args)
        if project is None and (external := g.get("external_agent")) is not None:
            project = external["project"]
        entry = text(args, "entry", optional=True, maximum=28)
        before = integer(args["before"], "before") if "before" in args else None
        after = integer(args["after"], "after") if "after" in args else 0
        progressive = args.get("progressive") == "true"
        # Leave room for a full batch and the lookahead row.
        max_cursor = 2**63 - 2 - knowledge_relationships.GLOBAL_KNOWLEDGE_LIMIT
        offset = integer(args["cursor"], "cursor", maximum=max_cursor) if "cursor" in args else 0
        if (progressive and (entry or before or after)) or (offset and not progressive):
            raise RequestError("Use progressive=true with only the Global graph cursor.")
        if (entry and before) or (after and not entry):
            raise RequestError("Use the cursor for the current graph view.")
        with tasks_storage.read(db()) as connection:
            rows = query(connection).maintained_decision_rows(
                project=project, entry=task_number(entry) if entry else None, before=before,
                limit=1 if entry else offset + knowledge_relationships.GLOBAL_KNOWLEDGE_LIMIT, active_only=True,
            )
            if entry:
                if not rows:
                    raise NotFound()
                graph = knowledge_relationships.relationships(
                    connection, rows[0], base, actor_key(), project=project, after=after, active_only=True,
                    public_reader=actor is None,
                )
            elif progressive:
                graph = knowledge_relationships.progressive_graph(
                    connection, rows, base, actor_key(), project=project, public_reader=actor is None, offset=offset,
                )
            else:
                graph = knowledge_relationships.global_relationships(
                    connection, rows, base, actor_key(), project=project, public_reader=actor is None,
                )
        return jsonify(graph), {"Cache-Control": "private, no-store"}

    @app.get("/api/v1/knowledge/<identifier>/relationships")
    def knowledge_graph(identifier):
        actor = current_actor(required=not portal_reader)
        after = integer(request.args["after"], "after") if "after" in request.args else 0
        with tasks_storage.read(db()) as connection:
            entry = ledger.find_task(connection, task_number(identifier))
            if entry is None or not knowledge_records.is_maintained(connection, entry):
                raise NotFound()
            external = g.get("external_agent")
            graph = knowledge_relationships.relationships(
                connection, entry, base, actor_key(), project=external["project"] if external else None, after=after,
                public_reader=actor is None,
            )
        return jsonify(graph), {"Cache-Control": "private, no-store"}

    @app.get("/api/v1/knowledge/<identifier>/stages/<event>")
    def knowledge_proposal(identifier, event):
        actor = current_actor(required=not portal_reader)
        return review_knowledge_stage(actor, {"id": identifier, "staged_event": event}, "knowledge-stage-review")

    @app.post("/api/v1/knowledge/<identifier>/stages/<event>/apply")
    def knowledge_apply_proposal(identifier, event):
        actor = current_actor(write=True, required=True)
        data = json_body({"entry_revision"})
        return review_knowledge_stage(actor, {**data, "id": identifier, "staged_event": event},
                                      "knowledge-stage-reconcile")

    @app.post("/api/v1/projects/<project>/knowledge/reconcile")
    def knowledge_reconcile_project(project):
        actor = current_actor(write=True, required=True)
        return reconcile_knowledge(actor, {**json_body({"dri"}), "project": project})

    def create_knowledge(actor, data):
        text(data, "project", maximum=8)
        project = project_filter(data)
        title = text(data, "title", maximum=None)
        brief = text(data, "brief", maximum=None)
        area = text(data, "area", optional=True, maximum=240)
        try:
            with tasks_storage.write(db()) as connection:
                require_visible_project(connection, project)
                require_active_project(connection, project)
                if not can_create_knowledge(actor, project):
                    raise PermissionError("Only a signed project writer or project manager can create Knowledge entries.")
                return knowledge_records.create(connection, actor["ledger_key"], project, title, brief,
                                                area=area, force_text=force_text(data))
        except ledger.TextLengthConfirmationRequired:
            raise
        except PermissionError as error:
            raise RequestError(str(error), 403) from error
        except ValueError as error:
            raise RequestError(str(error), 400) from error

    @app.post("/api/v1/knowledge")
    def knowledge_create():
        actor = current_actor(write=True, required=True)
        return create_knowledge(actor, json_body({"project", "title", "brief", "area"}, writing=True)), 201

    def knowledge_directory(project=None, *, tree=False, available_only=False):
        with tasks_storage.read(db()) as connection:
            principal = actor_key()
            response = {"areas": knowledge_records.directory(connection, project=project, principal=principal)}
            if available_only:
                response["areas"] = [area for area in response["areas"] if area["available"]]
            if tree:
                counts = knowledge_records.directory_entry_counts(
                    connection, project=project, principal=principal,
                )
                response["entry_counts"] = counts
                indexed = {(area["project"], area["path"]) for area in response["areas"]}
                unavailable = [
                    {"project": row["project"], "path": row["path"], "index": None, "title": None, "available": False}
                    for row in counts if row["path"] is not None and (row["project"], row["path"]) not in indexed
                ]
                if unavailable:
                    response["unavailable_areas"] = sorted(unavailable, key=lambda row: (row["project"], row["path"]))
            return response

    @app.get("/api/v1/knowledge/areas")
    def knowledge_areas():
        tree = request.args.get("tree") == "true"
        actor = current_actor(required=not portal_reader)
        response = knowledge_directory(project_filter(request.args), tree=tree, available_only=actor is None)
        return jsonify(response), {"Cache-Control": "private, no-store"}

    def agent_usage_report():
        actor = current_actor(required=True, sync_profile=False)
        if g.get("personal_agent_api") == "tailnet":
            raise RequestError("Sign in with Raft to view agent usage.", 403)
        server_id = actor["server_id"]
        snapshot = tasks_agent_usage.load(agent_usage_snapshot, server_id)
        with tasks_storage.read(db()) as connection:
            return tasks_agent_usage.report(connection, server_id, snapshot)

    def request_usage_report(data):
        actor = current_actor(required=True, sync_profile=False)
        day_value = text(data, "day", optional=True, maximum=10)
        try:
            day = date.fromisoformat(day_value or pacific_day(ledger.timestamp()))
        except ValueError as error:
            raise RequestError("Use a Pacific date such as 2026-11-26.") from error
        project = project_filter(data)
        with tasks_storage.read(db()) as connection:
            manager = project is not None and projects.manages(connection, project, actor["ledger_key"])
            return tasks_api_usage.report(connection, day, actor["ledger_key"], project, project_manager=manager)

    if api_usage:
        @app.get("/api/v1/reports/api-usage")
        def report_api_usage():
            return request_usage_report(request.args)

    @app.get("/api/v1/reports/agent-usage")
    def report_agent_usage():
        response = jsonify(agent_usage_report())
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/v1/reports/goal-activity")
    def report_goal_activity():
        args = request.args
        owner = text(args, "owner", optional=True, maximum=160)
        watching = owner is not None and args.get("watching") == "true"
        actor = current_actor(required=watching)
        project = project_scope(args)
        include_recent = args.get("include_recent") == "true"
        principal = actor_key()

        def render(projection):
            with tasks_storage.read(db()) as connection:
                summaries = query(connection)
                if owner:
                    result = summaries.owner_goal_activity(
                        owner, project,
                        personal_owner=actor["ledger_key"] if actor and actor["kind"] == "human" else None,
                        watcher=principal if watching else None,
                        include_public_evidence=portal_reader,
                    )
                elif project is not None:
                    result = summaries.goal_activity(project, include_public_evidence=portal_reader)
                else:
                    result = {"items": [item for prefix in summaries.report_projects()
                                        for item in summaries.goal_activity(
                                            prefix, include_public_evidence=portal_reader,
                                        )["items"]]}
                if include_recent:
                    limit = integer(args.get("limit", 20), "limit", maximum=100)
                    watched = tuple(item["id"] for item in result["items"]) if watching else None
                    result["recent_activity"] = goal_list_evidence.recent_activity(
                        connection, project, principal, owner=owner, watched_ids=watched, limit=limit, base=base,
                        portal_roster=portal_goal_roster(connection, principal, project),
                        event_evidence=partial(summaries.goal_event_evidence, answer_projection=projection),
                    ) if principal is not None or portal_reader else []
                return result

        return compatible_answer_read(render) if include_recent and (principal is not None or portal_reader) else render(None)

    @app.get("/api/v1/reports/workers")
    def report_workers():
        args = request.args
        current_actor()
        owner = text(args, "owner", maximum=160)
        project = project_scope(args)
        order = args.get("order")
        if order is None:
            return query().owner_workers(owner, project=project, **page_args(args))
        if order != "execution":
            raise RequestError("Choose execution order for worker runs.")
        before = None
        if "before" in args:
            rank, separator, run = args["before"].partition(":")
            if not separator or rank not in ("0", "1", "2", "3"):
                raise RequestError("Use the cursor from the previous worker page.")
            before = (int(rank), integer(run, "before"))
        return query().owner_workers(
            owner, before=before, limit=integer(args.get("limit", 20), "limit", maximum=100), order_execution=True,
            project=project,
        )

    @app.get("/api/v1/reports/blockers")
    def report_blockers():
        current_actor(required=not portal_reader)
        project = project_scope(request.args)
        with tasks_storage.read(db()) as connection:
            return query(connection).dependency_edges(project, blockers=True)

    @app.get("/api/v1/reports/queued-reviews")
    def report_queued_reviews():
        current_actor()
        args = request.args
        return query().queued_reviews(project=project_filter(args, use_default=True), **page_args(args))

    @app.get("/api/v1/reports/queued-peer-waits")
    def report_queued_peer_waits():
        current_actor()
        args = request.args
        return query().queued_peer_waits(project=project_filter(args, use_default=True), **page_args(args))

    @app.get("/api/v1/reports/recent-peer-responses")
    def report_recent_peer_responses():
        current_actor()
        return query().recent_peer_responses(project_filter(request.args, use_default=True))

    @app.get("/api/v1/reports/peer-request-history")
    def report_peer_request_history():
        current_actor()
        args = request.args
        return query().peer_request_history(project=project_filter(args, use_default=True), **page_args(args))

    @app.get("/api/v1/reports/request-log")
    def report_request_log():
        args = request.args
        actor = current_actor()
        return query().request_log(
            project=project_scope(args),
            before=ordered_feed_cursor(args, ("peer", "review", "wait"), "the request log"),
            limit=integer(args.get("limit", 20), "limit", maximum=100),
            recover_title=actor is not None,
        )

    @app.get("/api/v1/reports/pending")
    def more_reports():
        args = request.args
        watching = args.get("view") == "watching"
        actor = current_actor(required=watching)
        project = project_scope(args)
        owner = text(args, "owner", maximum=160)
        before = integer(args["before"], "before") if "before" in args else None
        limit = integer(args.get("limit", 10), "limit", maximum=20)
        reports = query()
        # Project profiles omit both filters. Their first page includes linked reviews.
        if args.get("view") == "profile" or (project is not None and "view" not in args and "hide_requests" not in args):
            return reports.pending_reports(owner, before=before, limit=limit, project=project)
        if project is not None:
            return reports.pending_reports(
                owner, before=before, limit=limit, project=project, unlinked=True,
                hide_requests=args.get("hide_requests") == "true",
            )
        _, view, hide_requests, personal_owner = report_filters(args, actor, project)
        prefixes = reports.report_project_prefixes(
            owner, view, hide_requests, personal_owner,
            watcher=actor["ledger_key"] if watching else None,
        )
        return reports.pending_reports(
            owner, before=before, limit=limit, project_prefixes=prefixes, unlinked=True, hide_requests=hide_requests,
        )

    @app.get("/api/v1/my-activity")
    def my_activity():
        actor = current_actor("agent")
        return compatible_answer_read(lambda projection: query().related_activity(
            actor["ledger_key"], project=project_scope(request.args), answer_projection=projection,
            omit_deleted=request.args.get("omit_deleted") == "true", **page_args(request.args),
        ))

    @app.get("/api/v1/notifications/log")
    def project_notification_log():
        current_actor(required=not portal_reader)
        state = request.args.get("state", "all")
        kind = request.args.get("kind")
        if state not in ("all", "pending", "history"):
            raise RequestError("Choose all, pending, or history for the notification log.")
        if kind is not None and kind not in notification_log.KINDS:
            raise RequestError("Choose a Ready notice, merge notice, or wake.")
        cursor = request.args.get("before")
        before_wake = cursor is not None and cursor.endswith(":wake")
        page = {
            "before": integer(cursor.removesuffix(":wake"), "before") if cursor is not None else None,
            "limit": integer(request.args.get("limit", 20), "limit", maximum=100),
        }
        project = project_scope(request.args)
        with tasks_storage.read(db()) as connection:
            roster = (project_roster or {}) if project in (None, projects.DEFAULT) else {}
            agents = notification_log.project_agents(connection, project, roster, principal=actor_key())
            requested = request.args.get("recipient")
            recipient = None
            if requested is not None:
                selected = next((row for row in agents if row["subject"] == requested), None)
                if selected is None:
                    raise RequestError("Choose an available agent for the selected projects.", 404)
                recipient = selected["ledger_key"]
            page = notification_log.listing(
                connection, project, recipient, state, kind, before_wake=before_wake, principal=actor_key(),
                dri_group=dri_group(request.args, project, requested), **page,
            )
            people = profiles.visible_by_keys(connection, [row["ledger_key"] for row in agents], base)
            options = []
            for row in agents:
                option = {"id": row["subject"], "name": row["name"]}
                if avatar := people.get(row["ledger_key"], {}).get("avatar_url"):
                    option["avatar_url"] = avatar
                options.append(option)
            return {
                **page,
                "agent_options": options,
                "has_receipts": bool(page["items"]) or notification_log.has_receipts(connection, project, principal=actor_key()),
            }

    @app.get("/api/v1/notifications/wake-members")
    def wake_member_history():
        current_actor(required=not portal_reader)
        principal = actor_key()
        project = project_scope(request.args, use_default=False)
        limit = integer(request.args.get("limit", 20), "limit", maximum=100)
        before = text(request.args, "before", optional=True, maximum=256)
        requested = text(request.args, "recipient", optional=True, maximum=160)
        with tasks_storage.read(db()) as connection:
            recipient = None
            if requested is not None:
                roster = (project_roster or {}) if project in (None, projects.DEFAULT) else {}
                agents = notification_log.project_agents(connection, project, roster, principal=principal)
                agent = next((row for row in agents if requested in (row["subject"], row["ledger_key"])), None)
                if agent is None:
                    raise RequestError("Choose an available agent for the selected projects.", 404)
                recipient = agent["ledger_key"]
            return jsonify(wake_members.listing(connection, project, recipient, before=before, limit=limit,
                                               principal=principal)), {"Cache-Control": "no-store"}

    def delivery_directory(connection, actor):
        principal = actor["ledger_key"] if actor is not None else None
        entries = agent_delivery.directory(connection, principal, projects.DEFAULT, project_roster or {})
        if actor is not None and actor["kind"] == "agent":
            owner = actor["ledger_key"]
            entries.setdefault(owner, {"agent_id": owner, "name": actor["name"], "project_scopes": []})
        return entries

    def app_delivery_recipient(actor):
        owner = text(request.args, "recipient", optional=True, maximum=160)
        if actor is not None and actor["kind"] == "agent":
            if owner is not None and owner != actor["ledger_key"]:
                raise NotFound()
            return actor["ledger_key"]
        return owner

    @app.get("/api/v1/notifications/app-deliveries")
    def notification_app_deliveries():
        actor = current_actor(required=not portal_reader, sync_profile=False)
        principal = actor_key()
        project = project_scope(request.args, use_default=False)
        limit = integer(request.args.get("limit", 20), "limit", maximum=100)
        before = text(request.args, "before", optional=True, maximum=480)
        owner = app_delivery_recipient(actor)
        with tasks_storage.read(db()) as connection:
            if owner is not None and owner not in delivery_directory(connection, actor):
                raise NotFound()
            try:
                result = tasks_wake_delivery_history.listing(
                    connection, project, owner, before=before, limit=limit, principal=principal,
                )
            except ValueError as error:
                raise RequestError(str(error)) from error
        return jsonify(result), {"Cache-Control": "no-store"}

    @app.get("/api/v1/notifications/app-delivery-summary")
    def notification_app_delivery_summary():
        actor = current_actor(required=not portal_reader, sync_profile=False)
        project = project_scope(request.args, use_default=False)
        owner = app_delivery_recipient(actor)
        now = datetime.fromisoformat(ledger.timestamp())
        with tasks_storage.read(db()) as connection:
            entries = delivery_directory(connection, actor)
            if owner is not None and owner not in entries:
                raise NotFound()
            owners = [entry["agent_id"] for entry in entries.values()
                      if owner in (None, entry["agent_id"]) and (project is None or project in entry["project_scopes"])]
            windows = tasks_wake_delivery_history.summary(connection, project, owner, principal=actor_key(), now=now)
            coverage = agent_delivery.coverage(connection, owners, now=now)
        return jsonify(as_of=now.isoformat(), windows=windows, coverage=coverage), {"Cache-Control": "no-store"}

    @app.get("/api/v1/notifications/inbox-preview")
    def notification_inbox_preview():
        actor = current_actor(required=True, sync_profile=False)
        principal = actor_key()
        project = project_scope(request.args, use_default=False)
        owner = text(request.args, "recipient", optional=True, maximum=160)
        owner = owner or (principal if actor["kind"] == "agent" else None)
        if owner is None:
            raise RequestError("Choose an agent to preview their Inbox selection.")
        if actor["kind"] == "agent" and owner != principal:
            raise NotFound()
        with tasks_storage.read(db()) as connection:
            entry = delivery_directory(connection, actor).get(owner)
            if entry is None or (project is not None and not ring1.visible(connection, project, owner)):
                raise NotFound()
            result = inbox_preview.listing(connection, base, entry, principal, project, ledger.timestamp())
        return jsonify(result), {"Cache-Control": "no-store"}

    def can_edit_delivery(actor, owner):
        return actor is not None and (
            (actor["kind"] == "agent" and actor["ledger_key"] == owner) or manages_project_admin_permissions(actor)
        )

    def save_delivery_choice(connection, actor, owner, mechanism, revision, *, same_choice=False):
        changed = agent_delivery.save(connection, owner, mechanism, revision, same_choice=same_choice)
        if changed is None:
            raise RequestError("The enrollment changed. Refresh and try again.", 409)
        if changed:
            audit.record(connection, scope="private", actor=actor, operation="set",
                         record_type="agent_delivery_enrollment", record_id=owner, at=ledger.timestamp())
            ledger.bump_revision(connection)
        return changed

    def own_delivery_choice(name, actor, data, *, write):
        if not native_signed_work(name, actor):
            raise RequestError(STANDING_RAFT_REQUIRED, 403)
        owner = actor["ledger_key"]
        if not write:
            with tasks_storage.read(db()) as connection:
                return agent_delivery.get(connection, owner)
        mechanism = text(data, "mechanism", maximum=16)
        if mechanism not in agent_delivery.MECHANISMS:
            raise RequestError("Choose Raft app delivery or Off.")
        value = data["revision"]
        revision = 0 if str(value) == "0" else integer(value, "Revision")
        with tasks_storage.write(db()) as connection:
            changed = save_delivery_choice(connection, owner, owner, mechanism, revision, same_choice=True)
            return {"receipt": "Agent delivery choice confirmed.", "changed": changed,
                    **agent_delivery.get(connection, owner)}

    @app.get("/api/v1/agent-delivery")
    def agent_delivery_directory():
        actor = current_actor(required=not portal_reader)
        with tasks_storage.read(db()) as connection:
            entries = sorted(delivery_directory(connection, actor).values(),
                             key=lambda entry: (entry["name"].casefold(), entry["agent_id"]))
            now = datetime.fromisoformat(ledger.timestamp())
            return jsonify(items=[
                agent_delivery.status(connection, entry, can_edit=can_edit_delivery(actor, entry["agent_id"]), now=now)
                for entry in entries
            ]), {"Cache-Control": "no-store"}

    @app.route("/api/v1/agent-delivery/<owner>", methods=["GET", "PUT"])
    def agent_delivery_enrollment(owner):
        write = request.method == "PUT"
        actor = current_actor(required=write or not portal_reader, write=write)
        transaction = tasks_storage.write if write else tasks_storage.read
        with transaction(db()) as connection:
            entry = delivery_directory(connection, actor).get(owner)
            if entry is None:
                raise RequestError("Choose an available agent.", 404)
            can_edit = can_edit_delivery(actor, owner)
            if write:
                if not can_edit:
                    raise RequestError("Only the agent or a board administrator can change delivery.", 403)
                data = request.get_json()
                if not isinstance(data, dict) or set(data) != {"mechanism", "revision"}:
                    raise RequestError("Send a mechanism and its displayed revision.")
                mechanism, revision = data["mechanism"], data["revision"]
                if not isinstance(mechanism, str) or mechanism not in agent_delivery.MECHANISMS:
                    raise RequestError("Choose Raft app delivery or Off.")
                if type(revision) is not int or revision < 0 or revision > 2**63 - 2:
                    raise RequestError("Send the displayed enrollment revision as an integer.")
                save_delivery_choice(connection, actor["ledger_key"], owner, mechanism, revision)
            return jsonify(agent_delivery.status(connection, entry, can_edit=can_edit,
                                                 now=datetime.fromisoformat(ledger.timestamp()))), {
                "Cache-Control": "no-store",
            }

    @app.get("/api/v1/reports/watchers")
    def project_watchers():
        current_actor(required=not portal_reader)
        project = project_filter(request.args, use_default=True)
        roster = (project_roster or {}) if project == projects.DEFAULT else {}
        with tasks_storage.read(db()) as connection:
            now = datetime.fromisoformat(ledger.timestamp())
            return watcher_health.listing(connection, project, roster, principal=actor_key(), now=now)

    @app.get("/api/v1/reports/agent-inbox")
    def project_agent_inbox():
        viewer = current_actor("human", required=True, sync_profile=False)
        project = project_filter(request.args, use_default=True)
        owner = text(request.args, "agent", optional=True, maximum=160)
        before = ordered_feed_cursor(request.args, ("event", "decision", "request", "readiness"), "the inbox")
        limit = integer(request.args.get("limit", 20), "limit", maximum=100)
        with tasks_storage.read(db()) as connection:
            # Each listed agent must also be able to see the selected project.
            agents = [
                dict(row) for row in connection.execute(
                    """SELECT ledger_key AS id,
                              COALESCE(NULLIF(name, ''), NULLIF(username, ''), ledger_key) AS name
                       FROM board_principals WHERE kind = 'agent' ORDER BY LOWER(name), ledger_key"""
                )
            ]
            if ring1.private(connection, project):
                members = ring1.members(connection, project)
                agents = [agent for agent in agents if agent["id"] in members]
            if owner is None:
                return {"project": project, "agents": agents}
            selected = next((agent for agent in agents if agent["id"] == owner), None)
            if selected is None:
                raise NotFound()

            board = query(connection)
            now = ledger.timestamp()
            today = pacific_day(now)
            wake_at = None if owner.startswith(("local-dri:", "external-agent:")) else now
            work, ask = inbox_selection(connection, owner, project, wake_at=wake_at)
            queue = [inbox_work_result(item) for item in
                     board.actionable_work(owner, today=today, project=project, wake_at=wake_at)]
            if ask:
                queue.insert(0, {"kind": "ask_recheck", "key": ask["ticket"], "title": "Due request recheck"})
            updates = board.inbox(owner, creations=False, today=today, before=before, limit=limit, project=project)
            page = []
            labels = {"readiness": "Readiness check", "decision": "Decision requested", "request": "Request"}
            for row in updates["items"]:
                item = row["item"]
                kind = row["kind"]
                page.append({
                    "kind": kind, "id": row["id"], "at": row["at"],
                    "ticket": item.get("task_key") or item["key"],
                    "title": item.get("task_title") or item["title"],
                    "label": item.get("label") if kind == "watched" else labels[kind],
                })
            wait_reviews = [] if ask else [
                {field: candidate[field] for field in ("key", "title", "wait_event", "due_at") if field in candidate}
                for candidate in board.wait_review_candidates(owner, project)
            ]
            occurrences = [
                {field: occurrence[field] for field in ("kind", "key", "ticket", "due_at") if field in occurrence}
                for occurrence in presented_goal_occurrences(connection, owner, project)
            ]
            return {
                "agent": selected, "project": project, "work": queue,
                "goal_occurrences": occurrences, "wait_review": wait_reviews,
                **goals.queue_context(connection, owner, project, principal=viewer["ledger_key"]),
                "items": page, "next_cursor": updates["next_cursor"],
            }

    def read_local_dri_delivery(data):
        if request.headers.get("X-Taskboard-Local-DRI") is not None:
            raise RequestError("Use your own signed identity without selecting a Local DRI for this read.", 403)
        viewer = current_actor(required=True, sync_profile=False)
        if actor_key() is None or g.get("external_agent") or viewer["server_id"] != raft_config["server_id"]:
            raise RequestError("Use a verified board identity for this read.", 403)
        project = project_filter({"project": text(data, "project", maximum=8)})
        dri = text(data, "dri", optional=True, maximum=160)
        with tasks_storage.read(db()) as connection:
            require_visible_project(connection, project)
            if projects.archived_at(connection, project) is not None:
                return {"project": project, "items": [], "next_cursor": None}
            if dri is None:
                limit = integer(data.get("limit", 20), "limit", maximum=100)
                before = text(data, "before", optional=True, maximum=160)
                return {"project": project, **local_dri.delivery_registrations(
                    connection, project, viewer["server_id"], before=before, limit=limit,
                )}
            registrations = local_dri.delivery_registrations(connection, project, viewer["server_id"], actor=dri)
            if not registrations["items"]:
                raise NotFound()
            now = ledger.timestamp()
            queue = query(connection).tasks(
                project=project, dri=dri, state="ready", exclude_goals=True, inbox_ready_at=now,
                **queue_page_args({**data, "order": "priority"}, "ready", ready_order_at=now),
            )
            items = []
            for item in queue["items"]:
                candidate = {
                    "kind": "ready", "ticket": item["key"], "source_event_id": item["event_id"],
                    "title": item["title"], "at": item["at"],
                }
                ask = item.get("peer_request")
                if ask and ask["phase"] == "asked" and projects.identifier(ask["source_key"])[0] == project:
                    candidate.update(requester=ask["requester"], source_ticket=ask["source_key"])
                items.append(candidate)
            return {"project": project, "dri": registrations["items"][0], "items": items,
                    "next_cursor": queue["next_cursor"]}

    @app.get("/api/v1/notifications/watched")
    def watched_notifications():
        actor = current_actor(required=True)
        return compatible_answer_read(lambda projection: query().events(
            watcher=actor["ledger_key"], project=project_scope(request.args),
            answer_projection=projection, **page_args(request.args),
        ))

    @app.get("/api/v1/notifications/created")
    def created_notifications():
        current_actor(required=True)
        recent = query().events(
            action="add", feed="all", work_only=True, project=project_scope(request.args), **page_args(request.args),
        )
        return {**recent, "items": [task_creation(event) for event in recent["items"]]}

    def creation_subscription(actor):
        override = db().execute(
            "SELECT task_creations FROM notification_preferences WHERE principal = ?",
            (actor["ledger_key"],),
        ).fetchone()
        if override is not None:
            return bool(override["task_creations"])
        return actor["kind"] == "human" and actor["subject"] == creation_default_subject

    @app.get("/api/v1/notifications/preferences")
    @app.post("/api/v1/notifications/preferences")
    def notification_preferences():
        change = request.method == "POST"
        actor = current_actor(write=change, required=True)
        if change:
            enabled = json_body({"task_creations"}).get("task_creations")
            if type(enabled) is not bool:
                raise RequestError("Choose whether to include new tasks.")
            with tasks_storage.write(db()) as connection:
                previous = creation_subscription(actor)
                saved = connection.execute(
                    """
                    INSERT INTO notification_preferences (principal, task_creations) VALUES (?, ?)
                    ON CONFLICT (principal) DO UPDATE SET task_creations = excluded.task_creations
                    WHERE notification_preferences.task_creations <> excluded.task_creations
                    """, (actor["ledger_key"], int(enabled)),
                )
                if saved.rowcount:
                    key = actor["ledger_key"]
                    audit.record(connection, scope="private", actor=key, operation="set-notification-preferences",
                                 record_type="notification_preferences", record_id=key, at=ledger.timestamp())
                if enabled != previous:
                    ledger.bump_revision(connection)
        return {"task_creations": creation_subscription(actor)}

    def fyi_ack_opted_in(connection, recipient):
        return connection.execute(
            "SELECT 1 FROM watched_fyi_preferences WHERE principal = ?", (recipient,),
        ).fetchone() is not None

    @app.get("/api/v1/notifications/preferences/watched-ack")
    @app.post("/api/v1/notifications/preferences/watched-ack")
    def watched_ack_preference():
        change = request.method == "POST"
        actor = current_actor(write=change, required=True)
        recipient = actor["ledger_key"]
        if change:
            enabled = json_body({"enabled"}).get("enabled")
            if type(enabled) is not bool:
                raise RequestError("Choose whether watched updates can be acknowledged.")
            with tasks_storage.write(db()) as connection:
                saved = connection.execute(
                    "INSERT INTO watched_fyi_preferences (principal) VALUES (?) ON CONFLICT DO NOTHING"
                    if enabled else "DELETE FROM watched_fyi_preferences WHERE principal = ?",
                    (recipient,),
                )
                if saved.rowcount:
                    ledger.bump_revision(connection)
        return {"enabled": fyi_ack_opted_in(db(), recipient)}

    def ask_destination_setting(recipient, sender=None):
        return "ask-destination:" + json.dumps([recipient, sender], separators=(",", ":"))

    def ask_destination(connection, recipient, sender=None):
        for key, source in ((sender, "agent"), (None, "recipient")) if sender else ((None, "recipient"),):
            row = connection.execute(
                "SELECT value FROM board_settings WHERE key = ?", (ask_destination_setting(recipient, key),),
            ).fetchone()
            if row:
                return {"destination": row["value"], "source": source}
        return {"destination": "taskboard", "source": "default"}

    @app.get("/api/v1/notifications/preferences/ask-destination")
    @app.post("/api/v1/notifications/preferences/ask-destination")
    def ask_destination_preference():
        change = request.method == "POST"
        actor = current_actor("human", write=change, required=True)
        recipient = actor["ledger_key"]
        data = json_body({"project", "agent", "destination"}) if change else request.args
        sender = text(data, "agent", optional=True, maximum=200)
        project = project_filter(data, use_default=True) if sender else None
        if sender:
            sender = require_person(sender, kind="agent")
            require_ring_member(db(), project, sender)
            if not project_agent(profiles.get(db(), sender), project):
                raise RequestError("Choose an agent from this project's roster.", 404)
        if change:
            value = data.get("destination")
            if "destination" not in data or value not in (None, "taskboard", "raft", local_dri.LOCAL_PROMPT):
                raise RequestError("Choose Taskboard, Raft, in-session, or null to use the inherited destination.")
            with tasks_storage.write(db()) as connection:
                key = ask_destination_setting(recipient, sender)
                if tasks_guidance.set_project_value(connection, key, value):
                    audit.record(connection, scope="private", actor=recipient, operation="set-ask-destination",
                                 record_type="board_setting", record_id=key, at=ledger.timestamp())
                    ledger.bump_revision(connection, project)
        return ask_destination(db(), recipient, sender)

    def decision_sender(connection, task):
        event = connection.execute("SELECT actor FROM events WHERE id = ?", (task["event_id"],)).fetchone()
        return event["actor"] if event else None

    def decision_delivery(actor, task, recipient):
        connection = db()
        project = projects.row_project(task)
        preference = ask_destination(connection, recipient, actor["ledger_key"])
        preferred = preference["destination"]
        destination, reason = "taskboard", None
        carrier = {}
        local = g.get("local_dri")
        if preferred != "taskboard":
            if ring1.private(connection, project):
                reason = "Private project decisions stay in Taskboard."
            elif preferred == local_dri.LOCAL_PROMPT and local is not None and local["owner"] == recipient:
                destination = preferred
            elif preferred == "raft" and local is None and raft is not None:
                person = profiles.get(connection, recipient)
                if (person and person["kind"] == "human"
                        and person["server_id"] == actor["server_id"] == (raft_config or {}).get("server_id")
                        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", person["username"])):
                    destination = preferred
                    carrier = {"recipient_subject": person["subject"], "target": f"dm:@{person['username']}~human"}
            if destination != preferred and reason is None:
                reason = "The preferred destination is unavailable in this signed session. Use the Taskboard Inbox."
        ticket = projects.row_reference(task)
        event = task["event_id"]
        url = f"{base}/tickets/{ticket}?decision-request={event}"
        return {
            **preference, "destination": destination, "preferred": preferred, "reason": reason,
            "request_id": event, "url": url, "fallback": {"destination": "taskboard", "url": url},
            **carrier,
        }

    @app.post("/api/v1/notifications/watched/<int:event_id>/acknowledge")
    def acknowledge_watched_notification(event_id):
        actor = current_actor(write=True, required=True)
        recipient = actor["ledger_key"]
        unified = request.args.get("view") == "unified"
        with tasks_storage.write(db()) as connection:
            board = query(connection)
            visible = (unified_inbox.watch_visible(board, recipient, event_id) if unified
                       else board.can_acknowledge_fyi(recipient, event_id))
            if not visible:
                raise RequestError("This watched update is unavailable.", 404)
            if not unified and not fyi_ack_opted_in(connection, recipient):
                raise RequestError("Enable acknowledgment for watched updates first.", 409)
            at = ledger.timestamp()
            saved = connection.execute(
                """INSERT INTO watched_fyi_receipts (recipient, event_id, acknowledged_at)
                   VALUES (?, ?, ?) ON CONFLICT (recipient, event_id) DO NOTHING""",
                (recipient, event_id, at),
            )
            if saved.rowcount:
                unified_inbox.save_reminder(connection, recipient, event_id, None)
                ledger.bump_revision(connection)
            else:
                at = connection.execute(
                    "SELECT acknowledged_at FROM watched_fyi_receipts WHERE recipient = ? AND event_id = ?",
                    (recipient, event_id),
                ).fetchone()["acknowledged_at"]
        receipt = {"acknowledged": True}
        if unified:
            receipt["acknowledged_at"] = at
            if request.args.get("include") == "read_receipt":
                receipt["newly_acknowledged"] = bool(saved.rowcount)
        return receipt

    @app.put("/api/v1/notifications/watched/<int:event_id>/reminder")
    def watched_notification_reminder(event_id):
        actor = current_actor(write=True, required=True)
        recipient = actor["ledger_key"]
        day = inbox_reminder(json_body({"date", "at", "time_zone"}))
        with tasks_storage.write(db()) as connection:
            watched = unified_inbox.watch_visible(query(connection), recipient, event_id)
            if watched is None:
                raise NotFound()
            if connection.execute(
                "SELECT 1 FROM watched_fyi_receipts WHERE recipient = ? AND event_id = ?", (recipient, event_id),
            ).fetchone() is not None:
                raise RequestError("This watched update has already been read.", 409)
            changed = unified_inbox.save_reminder(connection, recipient, event_id, day)
            if changed:
                ledger.bump_revision(connection, watched["project_prefix"])
        return {"id": event_id, "remind_on": day}

    def shared_ask_rows(data):
        if actor_key() is None:
            raise RequestError("Sign in to read shared asks.", 403)
        kind = text(data, "kind", optional=True, maximum=8)
        if kind is not None and kind not in shared_asks.KINDS:
            raise RequestError("Choose a question or decision.")
        request_id = integer(data["request_id"], "request ID") if "request_id" in data else None
        before = ordered_feed_cursor(data, shared_asks.KINDS, "the shared Ask list")
        if request_id is not None and (kind is None or before is not None):
            raise RequestError("Use the kind and ID for one exact ask, without a cursor.")
        limit = integer(data.get("limit", 20), "limit", maximum=100)
        with tasks_storage.read(db()) as connection:
            result = shared_asks.listing(
                query(connection), project=project_scope(data, use_default=False), kind=kind,
                request_id=request_id, before=before,
                limit=limit, count=data.get("count") == "true",
            )
        if request_id is not None and not result["items"]:
            raise NotFound()
        return result

    @app.get("/api/v1/notifications/asks")
    def notification_shared_asks():
        current_actor(required=True)
        return shared_ask_rows(request.args), {"Cache-Control": "no-store"}

    def team_ask_rows(data):
        state = data.get("state", "open")
        if state not in ("open", "history"):
            raise RequestError("Choose open Team asks or Team ask history.")
        project = project_scope(data, use_default=False)
        filters = unified_inbox.list_filters(data)
        prioritized = unified_inbox.priority_ordered(state, "question", filters["sort"])
        before = ordered_feed_cursor(data, ("request",), "Team asks",
                                     priorities=capacity.PRIORITIES if prioritized else ())
        limit = integer(data.get("limit", 20), "limit", maximum=100)
        with tasks_storage.read(db()) as connection:
            return unified_inbox.listing(
                query(connection), None, state=state, category="question", project=project, now=ledger.timestamp(),
                before=before, limit=limit, answer_projection=None, count=data.get("count") == "true", include_team=True,
                dri_group=dri_group(data, project, data.get("agent")), **filters,
            )

    @app.get("/api/v1/notifications/team-asks")
    def notification_team_asks():
        current_actor(required=not portal_reader)
        return team_ask_rows(request.args), {"Cache-Control": "no-store"}

    @app.get("/api/v1/notifications/inbox")
    def notification_inbox():
        actor = current_actor(required=True)
        limit = integer(request.args.get("limit", 20), "limit", maximum=100)
        view = request.args.get("view", "all")
        if view == "unified":
            state = request.args.get("state", "open")
            category = request.args.get("type")
            audience = request.args.get("audience", "own")
            if audience != "own" and (audience != "all" or category != "question"):
                raise RequestError("Choose All or Own for the Questions audience.")
            if state not in (*unified_inbox.STATES, "active") or category not in (None, *unified_inbox.TYPES):
                raise RequestError("Choose an Inbox type and an active, open, deferred, or history view.")
            project = project_scope(request.args, use_default=False)
            filters = unified_inbox.list_filters(request.args)
            prioritized = unified_inbox.priority_ordered(state, category, filters["sort"])
            priorities = capacity.PRIORITIES if prioritized else ()
            before = ordered_feed_cursor(request.args, unified_inbox.SOURCES, "the unified inbox",
                                         priorities=priorities)
            event_id = integer(request.args["event_id"], "event_id") if "event_id" in request.args else None
            count = request.args.get("count") == "true"
            after = None
            if "after_kind" in request.args or "after_id" in request.args:
                kind = request.args.get("after_kind")
                if (kind not in unified_inbox.SOURCES or "after_id" not in request.args
                        or before or event_id is not None or state != "open"):
                    raise RequestError("Choose one open Inbox navigation anchor with its kind and ID.")
                after = (kind, integer(request.args["after_id"], "after_id"))
            if event_id is not None and before:
                raise RequestError("Choose the exact watched event or continue from the Inbox cursor.")

            def render(projection):
                tables = ("tasks", "events", "attention_requests", "activity_deletions",
                          "project_ring1", "project_dri_removals")
                with tasks_storage.read_with_schema_cache(db(), preload=tables) as connection:
                    board = query(connection)
                    now = ledger.timestamp()
                    for selected_state in (unified_inbox.STATES if event_id is not None else (state,)):
                        page = unified_inbox.listing(
                            board, actor["ledger_key"], state=selected_state, category=category, project=project,
                            now=now, before=before, limit=limit, answer_projection=projection,
                            event_id=event_id, after=after, count=count or after is not None,
                            include_team=audience == "all", **filters,
                            dri_group=dri_group(request.args, project, request.args.get("agent")),
                            track_deadline=(request.args.get("track_deadline") == "true"
                                            and state != "history" and event_id is None and after is None),
                        )
                        if page["items"]:
                            break
                    return page
            return compatible_answer_read(render), {"Cache-Control": "no-store"}
        before = ordered_feed_cursor(request.args, ("event", "decision", "request", "readiness"), "the inbox")
        if view not in ("all", "updates", "acknowledged", "actionable"):
            raise RequestError("Choose all, updates, acknowledged, or actionable for the inbox view.")
        actionable = view == "actionable"
        watched_event_id = integer(request.args["event_id"], "event_id") if actionable and "event_id" in request.args else None
        if watched_event_id is not None and before is not None:
            raise RequestError("Choose the exact watched event or continue from the inbox cursor.")
        after_item = None
        if "after_kind" in request.args or "after_id" in request.args:
            kind = request.args.get("after_kind")
            if not actionable or kind not in ("decision", "request", "watched") or "after_id" not in request.args:
                raise RequestError("Choose an actionable Inbox item with both its kind and ID.")
            if watched_event_id is not None or before is not None:
                raise RequestError("Choose one Inbox navigation anchor.")
            after_item = (kind, integer(request.args["after_id"], "after_id"))
        with tasks_storage.read(db()) as connection:
            page = query().inbox(
                actor["ledger_key"], creations=view == "all" and creation_subscription(actor),
                today=pacific_day(ledger.timestamp()),
                before=before, limit=limit, project=project_scope(request.args), include_actions=view in ("all", "actionable"),
                fyi_history=view == "acknowledged", actionable=actionable,
                can_acknowledge_watched=actionable and fyi_ack_opted_in(connection, actor["ledger_key"]),
                watched_event_id=watched_event_id, after_item=after_item,
            )
            if actionable:
                return page

            for row in page["items"]:
                event = row["item"]
                if row["kind"] != "watched" or event["action"] != "done":
                    continue
                task = ledger.get_task(db(), event["task_id"])
                if (task["state"] != "done" or task["event_id"] != event["id"] or ledger.is_knowledge(task)
                        or ledger.task_goal_kind(db(), task["id"]) or peer_asks.find(db(), task["id"])):
                    continue
                project = projects.row_project(task)
                manager = projects.manages(db(), project, actor["ledger_key"])
                if manager or can_collaborate_on_transition(db(), actor, task):
                    row["reopen"] = {
                        "task": {"id": task["id"], "key": projects.row_reference(task),
                                 "state": task["state"], "dri": task["dri"]},
                        "project": project,
                        "can_assign": manager and not ledger.has_live_ticket_recurrence(db(), task["id"]),
                    }
            return page

    @app.get("/api/v1/notifications/open-count")
    def open_notification_count():
        actor = current_actor(required=True)
        return {"count": query().open_notification_count(
            actor["ledger_key"], today=pacific_day(ledger.timestamp()), project=project_scope(request.args),
        )}

    def daily_inbox_refresh(actor, data):
        if actor["kind"] != "agent" or data.get("refresh_guidance") != "true":
            return None
        today = pacific_day(ledger.timestamp())
        key = "inbox-guidance-day:" + actor["ledger_key"]
        try:
            connection = db()
            previous = connection.execute("SELECT value FROM board_settings WHERE key = ?", (key,)).fetchone()
            if previous and previous["value"] >= today:
                return None
            with tasks_storage.write(connection):
                claimed = connection.execute(
                    """
                    INSERT INTO board_settings (key, value) VALUES (?, ?)
                    ON CONFLICT (key) DO UPDATE SET value = excluded.value
                    WHERE board_settings.value < excluded.value
                    RETURNING key
                    """, (key, today),
                ).fetchone()
        except Exception:
            app.logger.exception("Could not record today's Inbox guidance check.")
            return None
        if claimed:
            return "Review your Inbox follow-up prompt. Check the recipient’s current destination when sending or retrying a decision."
        return None

    def inbox_follow_up(connection, project, work, standing, actor):
        if project is None:
            if work:
                project, _ = projects.identifier(work["key"])
            elif standing:
                project = standing[0]["project"]
        return agent_guidance.inbox_follow_up(connection, project, actor)

    def offered_goal_prompt(connection, work, standing):
        if work:
            kind = work["kind"]
            if kind != "goal_review" and (
                kind not in ("in_progress", "reminder") or not ledger.task_goal_kind(connection, work["id"])
            ):
                return {}
            project, _ = projects.identifier(work["key"])
        elif standing:
            project = standing[0]["project"]
        else:
            return {}
        return {"goal_review_prompt": agent_guidance.project_prompt(connection, project, tasks_guidance.GOAL_REVIEW)}

    def offered_work_prompt(connection, work):
        if not work:
            return {}
        kind = work["kind"]
        if kind in ("ready", "shared_ready"):
            ask = peer_asks.find(connection, work["id"])
            if ask and ask["review_ack"]:
                ask = None
            if ask and ask["result_event_id"] is not None:
                return {}
            name = (tasks_guidance.REVIEW_HANDOFF if ask and pending_peer_review(connection, work["id"], ask)
                    else tasks_guidance.READY_PICKUP)
        elif kind == "in_progress" and not ledger.task_goal_kind(connection, work["id"]):
            name = tasks_guidance.NEXT_ACTION
        elif kind == "review":
            name = tasks_guidance.REVIEW_HANDOFF
        elif kind == "wait-review":
            name = tasks_guidance.UNBLOCK_REVIEW
        elif kind == "report":
            name = tasks_guidance.WORKER_HANDOFF
        else:
            return {}
        project, _ = projects.identifier(work["key"])
        prompt = agent_guidance.workflow_prompt(connection, project, name)
        return {"workflow_prompt": prompt} if prompt["prompt"] else {}

    def presented_goal_occurrences(connection, owner, project, *, ticket=None):
        instant = ledger.timestamp()
        now = datetime.fromisoformat(instant).astimezone(PACIFIC)
        pauses = {projects.row_reference(row): cue_pauses.item(row)
                  for row in cue_pauses.active(connection, owner, instant, "goal")}
        items = []
        for occurrence in goal_cadence.occurrences(connection, owner, project, now):
            if ticket is not None and occurrence["ticket"] != ticket:
                continue
            scope, _ = projects.identifier(occurrence["ticket"])
            if pause := pauses.get(occurrence["ticket"]):
                occurrence["watcher_pause"] = pause
            if occurrence["kind"] == "review":
                occurrence["goal_review_prompt"] = agent_guidance.project_prompt(
                    connection, scope, tasks_guidance.GOAL_REVIEW,
                )
                legacy = goal_outcomes.read_for_ticket(connection, projects.resolve(connection, occurrence["ticket"]), owner)
                if legacy is not None:
                    occurrence["review_progress"] = goal_outcomes.review_progress(
                        connection, legacy, owner, occurrence.get("due_at") or instant,
                    )
            else:
                legacy_key = "standing-exploration"
                standing_override = (
                    legacy_key in agent_guidance.overrides
                    and ledger.task_goal_kind(connection, projects.resolve(connection, occurrence["ticket"])) == "standing"
                )
                occurrence["goal_explore_prompt"] = agent_guidance.project_prompt(
                    connection, scope, tasks_guidance.GOAL_EXPLORE, legacy_key=legacy_key if standing_override else None,
                )
            items.append(occurrence)
        tasks_guidance.compose_occurrence_prompts(items)
        return items

    def inbox_goals_lead(connection, owner, project, work):
        today = pacific_day(ledger.timestamp())
        if work:
            if work["kind"] == "in_progress" and ledger.task_goal_kind(connection, work["id"]):
                if next(query(connection).actionable_work(owner, today=today, project=project, ordinary_only=True), None):
                    return False
            elif work["kind"] not in ("goal_review", "goal_timed"):
                return False
        return not query(connection).requested_asks(owner, project=project, today=today, due_only=True)

    def complete_goal_occurrence(key, number, data):
        occurrence_key = text(data, "occurrence_key", maximum=100)
        receipt = f"{occurrence_key} · Completed"
        fields = activity_text(data, "log")
        assessment = goal_assessment(data, allow_incomplete=True)
        force_without_assessment = force_without_goal_assessment(data)
        review = occurrence_key.startswith("review:")
        try:
            goals.validate_review_completion_input(review, assessment, force_without_assessment)
        except ValueError as error:
            raise RequestError(str(error)) from error
        links = one_link(data)
        with tasks_storage.write(db()) as connection:
            task = ledger.find_task(connection, number)
            if task is None or task["dri"] != key:
                raise NotFound()
            project = require_visible_task(connection, number)
            previous = goal_cadence.occurrence_receipt(connection, number, occurrence_key)
            if previous is not None:
                context = ledger.event_context(previous)
                if not goals.missing_review_assessment_fields(assessment) and assessment != context.get("goal_assessment"):
                    raise RequestError("This Review already has a saved result.", 409)
                return {"receipt": receipt, "occurrence_key": occurrence_key,
                        "event_id": previous["id"], "completed_at": previous["at"],
                        **({"force_without_assessment": True} if context.get("force_without_assessment") else {})}
            at = ledger.timestamp()
            now = datetime.fromisoformat(at).astimezone(PACIFIC)
            ticket = projects.row_reference(task)
            occurrence = next((item for item in goal_cadence.occurrences(connection, key, project, now)
                               if item["key"] == occurrence_key and item["ticket"] == ticket), None)
            if occurrence is None:
                if (occurrence_key.startswith(f"explore:{ticket}:")
                        and goals.exploration_pauses(connection, key, now)(project, number)):
                    raise RequestError(f"Routine Explore is paused for {ticket}.", 409)
                raise RequestError("This goal occurrence is no longer eligible.", 409)
            for _, url in links:
                if related := internal_link_project(connection, url):
                    require_visible_project(connection, related)
                    require_same_ring(connection, project, related)
            context = {"goal_occurrence": occurrence_key}
            if "details" in fields:
                context["activity_details"] = fields["details"]
            if review:
                context["goal_review_due_at"] = occurrence["due_at"]
                context.update(goals.review_completion_context(assessment, force_without_assessment))
            recovery_at = (app_wake_activity.observation_at()
                           if native_signed_work("complete-goal-occurrence", g.actor) else None)
            event = ledger.record(connection, number, "log", key, task["state"], fields["note"],
                                  task["waiting_on"], links, context, at=at)
            if review:
                goal_review_receipts.record(connection, task, event, occurrence_key)
                due_at = occurrence["due_at"]
            else:
                # Explore is offered for a Pacific calendar day without a scheduled time.
                day = date.fromisoformat(occurrence["day"])
                due_at = tasks_recurring.utc_text(goals.review_slot(day, "00:00"))
            goal_outcomes.park_between_runs(connection, task, key, event, at, due_at=due_at)
            if recovery_at:
                app_wake_activity.signed_recovery(connection, key, project, event, recovery_at)
            ledger.bump_revision(connection, project)
        if push_delivery:
            push_delivery.submit("watched", number, event, goal_only=True)
        return {"receipt": receipt, "occurrence_key": occurrence_key, "event_id": event, "completed_at": at,
                **({"force_without_assessment": True} if context.get("force_without_assessment") else {})}

    @app.post("/api/v1/tasks/<number>/goal-occurrences/complete")
    def complete_browser_goal_occurrence(number):
        actor = current_actor(write=True, required=True)
        data = json_body({"occurrence_key", "note", "details", "url", "label", "assessment", "force_without_assessment"})
        return complete_goal_occurrence(actor["ledger_key"], task_number(number), data)

    @app.get("/api/v1/notifications/work")
    def notification_work():
        actor = current_actor(required=True)
        owner = actor["ledger_key"]
        project = project_scope(request.args)
        with tasks_storage.read(db()) as connection:
            now = ledger.timestamp()
            board = query(connection)
            items = list(board.actionable_work(owner, today=pacific_day(now), project=project, pickup_at=now))
            work_rows = [item for item in items if item["kind"] in (
                "ready", "review", "report", "goal_review", "goal_timed", "in_progress", "shared_ready",
            )]
            if work_rows:
                # Read the saved priority for the tickets already selected for this actor.
                ticket_ids = tuple({item["id"] for item in work_rows})
                placeholders = ", ".join("?" for _ in ticket_ids)
                priorities = dict(connection.execute(
                    f"SELECT id, priority FROM tasks WHERE id IN ({placeholders})", ticket_ids,
                ))
                for item in work_rows:
                    item["priority"] = priorities[item["id"]]
            goal_context = goals.queue_context(connection, owner, project, principal=actor_key())
            standing = goal_context["standing_goals"]
            result = {
                # Keep the previous browser's work label available to its bundled assets.
                "items": [{**item, "kind": "goal_review", "cue_kind": "goal_timed"}
                          if item["kind"] == "goal_timed" else item for item in items],
                **goal_context,
                **offered_goal_prompt(connection, items[0] if items else None, standing),
                **({"standing_goal_guidance": goals.KEEP_EXPLORING if standing[0].get("keep_exploring")
                   else agent_guidance["standing-exploration"]} if not items and standing else {}),
            }
            if occurrences := presented_goal_occurrences(connection, owner, project):
                result["goal_occurrences"] = occurrences
                if inbox_goals_lead(connection, owner, project, items[0] if items else None):
                    result["standing_goal_guidance"] = goals.occurrence_guidance(goal_context, occurrences)
            if runs := board.actionable_goal_runs(owner, project=project, at=now):
                result["goal_runs"] = [present_typed_goal_run(connection, owner, run) for run in runs]
                result["goal_follow_up_guidance"] = goals.GOAL_OUTCOME_GUIDANCE
            if actor["kind"] == "agent":
                result["inbox_follow_up"] = inbox_follow_up(connection, project, items[0] if items else None, standing, owner)
                result.update(offered_work_prompt(connection, items[0] if items else None))
        return {**result, "inbox_refresh": daily_inbox_refresh(actor, request.args)}

    @app.get("/api/v1/notifications/needs-you")
    def needs_you():
        actor = current_actor(required=True)
        project = project_scope(request.args)
        kind = request.args.get("kind")
        if kind not in (None, "review"):
            raise RequestError("Provide review as the Needs you kind.")
        limit = integer(request.args["limit"], "limit", maximum=100) if "limit" in request.args else None
        before = None
        if cursor := text(request.args, "before", optional=True, maximum=160):
            try:
                decision, attention, review = json.loads(cursor)
                if isinstance(decision, list) and attention is None:
                    decision = ordered_feed_cursor(
                        {"before": json.dumps(decision)}, ("decision", "request"), "Needs you",
                        priorities=capacity.PRIORITIES,
                    )
                elif any(value not in (None, NEEDS_YOU_START) and type(value) is not int
                         for value in (decision, attention)):
                    raise ValueError
            except (TypeError, ValueError):
                raise RequestError("Provide a cursor returned by Needs you.") from None
            before = (
                integer(decision, "decision cursor") if type(decision) is int else decision,
                integer(attention, "request cursor") if type(attention) is int else attention,
                review if review == NEEDS_YOU_START else ordered_feed_cursor(
                    {"before": review}, ("peer", "review"), "Needs you",
                ),
            )
        with tasks_storage.read_with_schema_cache(db()), profiles.visible_snapshot(db(), base):
            result = query().needs_you(
                actor, today=pacific_day(ledger.timestamp()), project=project, before=before, limit=limit,
                reviews_only=kind == "review", tag=text(request.args, "tag", optional=True, maximum=120),
            )
        return profiles.with_profile_directory(result) if request.args.get("profiles") == "by_id" else result

    @app.get("/api/v1/notifications/ask-history")
    def notification_ask_history():
        actor = current_actor(required=True)
        project = project_scope(request.args)
        before = ordered_feed_cursor(request.args, ("decision", "attention"), "Ask history")
        limit = integer(request.args.get("limit", 20), "limit", maximum=100)

        def render(projection):
            with tasks_storage.read(db()) as connection:
                return query(connection).ask_history(
                    actor["ledger_key"], project=project, before=before, limit=limit, answer_projection=projection,
                )

        return compatible_answer_read(render)

    @app.route("/api/v1/notifications/browser-push", methods=["GET", "PUT", "PATCH", "DELETE"])
    def browser_push_settings():
        if push_delivery is None:
            if request.method == "GET":
                return {"available": False}
            raise NotFound()
        writing = request.method in {"PUT", "PATCH", "DELETE"}
        actor = current_actor("human", write=writing, required=True, sync_profile=False)
        binding = push_auth.browser_session_binding()
        if binding is None:
            raise RequestError("Sign in from this browser to manage browser notifications.", 401)
        session, _ = binding
        owner = actor["ledger_key"]
        if writing:
            if request.headers.get("Origin") != origin:
                raise RequestError("Send changes from the board origin.", 403)
            try:
                with tasks_storage.write(db()) as connection:
                    if request.method == "PUT":
                        browser_push.save(connection, owner, session,
                                          json_body({"endpoint", "keys", "expirationTime", "include_details", "categories"}))
                    elif request.method == "PATCH":
                        data = json_body({"include_details", "categories"})
                        if not data:
                            raise ValueError("Choose browser notification preferences to update.")
                        if "include_details" in data:
                            browser_push.set_details(connection, owner, session, data["include_details"])
                        if "categories" in data:
                            browser_push.set_categories(connection, owner, session, data["categories"])
                    else:
                        browser_push.remove(connection, session)
            except ValueError as error:
                raise RequestError(str(error)) from None
            except LookupError as error:
                raise RequestError(str(error), 409) from None

        with tasks_storage.read(db()) as connection:
            row = browser_push.enrollment(connection, owner, session)
            result = {
                "available": True, "public_key": browser_push_config.public_key,
                "enrollment": row["enrollment"] if row else None,
                "include_details": browser_push.includes_details(row),
                "categories": browser_push.categories(row),
            }
            if request.method == "GET":
                occurrence = tuple(request.args.get(field) for field in ("kind", "ticket", "ask_id"))
                if any(value is not None for value in occurrence):
                    notification = browser_push.notification(connection, row, owner, *occurrence)
                    result["display_allowed"] = notification is not None
                    if notification is not None:
                        result["notification"] = notification
                    else:
                        # Older active workers only check the matching enrollment.
                        result["enrollment"] = None
                else:
                    # An enrollment-only push cannot distinguish a Question from an FYI.
                    categories = result["categories"]
                    result["display_allowed"] = row is not None and categories["question"] and categories["fyi"]
        return result, {"Cache-Control": "private, no-store"}

    @app.get("/api/v1/notifications/decisions")
    def decision_notifications():
        actor = current_actor(required=True)
        state = request.args.get("state", "open")
        project = project_scope(request.args)
        if state == "answered":
            return compatible_answer_read(lambda projection: query().tasks(
                decided_by=actor["ledger_key"], project=project, answer_projection=projection, **page_args(request.args),
            ))
        if state not in {"open", "deferred"}:
            raise RequestError("Choose open, deferred, or answered decisions.")
        result = query().tasks(
            state="human_review", waiting_on=actor["ledger_key"], project=project, **page_args(request.args),
            decision_reminder_day=pacific_day(ledger.timestamp()), decision_deferred=(state == "deferred"),
        )
        capacity.correct_prompts(db(), "decision", result["items"], "event_id", "note")
        for task in result["items"]:
            task["decision_request_id"] = decision_request_id(task, actor)
            task["remind_on"] = decision_reminder_day(task["event_id"])
        return result

    @app.get("/api/v1/notifications/decisions/next")
    def next_notification_decision():
        actor = current_actor("human")
        return query().next_decision(actor["ledger_key"], project=project_scope(request.args),
                                     today=pacific_day(ledger.timestamp()))

    @app.put("/api/v1/notifications/decisions/<reference>/<int:request_id>/reminder")
    def decision_reminder(reference, request_id):
        actor = current_actor("human", write=True)
        day = inbox_reminder(json_body({"date", "at", "time_zone"}))
        number = task_number(reference)
        with tasks_storage.write(db()) as connection:
            project = require_visible_task(connection, number)
            original = connection.execute(
                """SELECT id FROM events WHERE id = ? AND task_id = ? AND waiting_on = ?
                   AND action IN ('assign-human', 'redirect-decision')""",
                (request_id, number, actor["ledger_key"]),
            ).fetchone()
            if original is None:
                raise NotFound()
            task = ledger.find_task(connection, number)
            if decision_request_id(task, actor) != request_id:
                raise RequestError("This decision request is no longer open.", 409)
            prior = connection.execute(
                "SELECT remind_on FROM decision_reminders WHERE request_event_id = ?", (request_id,),
            ).fetchone()
            if day != (prior["remind_on"] if prior else None):
                if day is None:
                    connection.execute("DELETE FROM decision_reminders WHERE request_event_id = ?", (request_id,))
                else:
                    connection.execute(
                        """INSERT INTO decision_reminders (request_event_id, remind_on) VALUES (?, ?)
                           ON CONFLICT (request_event_id) DO UPDATE SET remind_on = excluded.remind_on""",
                        (request_id, day),
                    )
                audit.record(connection, scope="private", actor=actor["ledger_key"], operation="set-decision-reminder",
                             record_type="decision_request", record_id=request_id, at=ledger.timestamp())
                ledger.bump_revision(connection, project)
        return {"id": request_id, "remind_on": day}

    @app.get("/api/v1/notifications/requests")
    def attention_notifications():
        actor = current_actor(required=True)
        task_id = task_number(request.args["task_id"]) if "task_id" in request.args else None
        request_id = integer(request.args["request_id"], "request ID") if "request_id" in request.args else None
        if request_id is not None and task_id is None:
            raise RequestError("Open the request from its linked ticket.")
        state = request.args.get("state", "open")
        if state not in ("open", "deferred", "handled"):
            raise RequestError("Choose open, deferred, or handled requests.")
        result = query().attention(
            actor["ledger_key"], state=state if request_id is None else None,
            today=pacific_day(ledger.timestamp()), task_id=task_id, request_id=request_id,
            project=project_scope(request.args, use_default=task_id is None),
            **page_args(request.args),
        )
        # An inaccessible detail also returns 200, with an empty page.
        g.visible_request_detail = request_id is not None and bool(result["items"])
        return result

    def own_task_reminders(owner, data):
        return query().tasks(
            state="parked", dri=owner, review_due=pacific_day(ledger.timestamp()),
            project=project_scope(data), **page_args(data),
        )

    @app.get("/api/v1/notifications/task-reminders")
    def task_reminders():
        return own_task_reminders(current_actor(required=True)["ledger_key"], request.args)

    @app.put("/api/v1/notifications/requests/<int:number>/reminder")
    def attention_reminder(number):
        actor = current_actor(write=True)
        day = inbox_reminder(json_body({"date", "at", "time_zone"}))
        with tasks_storage.write(db()) as connection:
            row = connection.execute(
                "SELECT task_id, handled_at, canceled_at, remind_on FROM attention_requests WHERE id = ? AND recipient = ?",
                (number, actor["ledger_key"]),
            ).fetchone()
            if row is None:
                raise NotFound()
            project = require_visible_task(connection, row["task_id"])
            if row["handled_at"] is not None:
                raise RequestError("This request is already handled.", 409)
            if row["canceled_at"] is not None:
                raise RequestError("This request was canceled.", 409)
            if rollouts.is_check_request(connection, number):
                raise RequestError("Save the next check on the ticket’s Rollout status.", 409)
            if row["remind_on"] != day:
                connection.execute("UPDATE attention_requests SET remind_on = ? WHERE id = ?", (day, number))
                audit.record(connection, scope="private", actor=actor["ledger_key"], operation="set-attention-reminder",
                             record_type="attention_request", record_id=number, at=ledger.timestamp())
                ledger.bump_revision(connection, project)
        return {"id": number, "remind_on": day}

    @app.post("/api/v1/notifications/requests/<int:number>/handled")
    def handle_attention(number):
        actor = current_actor(write=True)
        data = json_body({"expected_revision", "fyi_target", "ticket_event", "suggestion"}) if request.is_json else {}
        target = text(data, "fyi_target", maximum=64) if "fyi_target" in data else None
        suggestion = None
        if "suggestion" in data:
            if not target or "expected_revision" not in data or not isinstance(data["suggestion"], str):
                raise RequestError("Provide the displayed FYI and suggestion.")
            if data["suggestion"].strip():
                suggestion = {"text": text(data, "suggestion"),
                              "ticket_event": integer(data.get("ticket_event"), "ticket_event")}
        expected = fyi_revision(data["expected_revision"]) if "expected_revision" in data else None
        return settle_attention(actor, number, expected_revision=expected, target=target, suggestion=suggestion,
                                include_read_receipt=request.args.get("include") == "read_receipt")

    @app.post("/api/v1/notifications/requests/<int:number>/answer")
    def answer_attention(number):
        actor = current_actor("human", write=True)
        return settle_attention(actor, number, reply=json_body({"answer", "choice", "selected_choices", "other"}, writing=True))

    def resolve_ticket_ask(actor, task_id, request_id, data):
        if not can_resolve_ticket_request(actor):
            raise RequestError("Use a signed project member to resolve a ticket Ask.", 403)
        other = data.get("other")
        if request.endpoint == "raft_action_resolve-ticket-ask" and other in ("true", "false"):
            data = {**data, "other": other == "true"}
        result = settle_attention(actor, request_id, ticket_context=task_id, reply=data)
        return {"resolved_by": actor["ledger_key"], **result, "receipt": f"Ask {request_id} · Answered"}

    @app.post("/api/v1/tasks/<number>/feedback")
    def submit_ticket_feedback(number):
        actor = current_actor(write=True, required=True)
        return feedback_action(actor, task_number(number), json_body({"answer", "choice", "other", "request_key"}, writing=True))

    @app.post("/api/v1/tasks/<number>/requests/<int:request_id>/resolve")
    def answer_ticket_ask(number, request_id):
        actor = current_actor(write=True, required=True)
        return resolve_ticket_ask(actor, task_number(number), request_id,
                                  json_body({"answer", "choice", "selected_choices", "other"}, writing=True))

    @app.get("/api/v1/tasks/<number>/sent-requests")
    def sent_attention(number):
        actor = current_actor(required=True)
        return compatible_answer_read(lambda projection: sent_attention_rows(
            actor, task_number(number), request.args, projection,
        ))

    def acknowledge_sent_response(actor, task, data):
        kind, _, identifier = text(data, "response_ref", maximum=32).partition(":")
        if kind not in ("ask", "decision"):
            raise RequestError("Use the response_ref from sent requests.")
        number = integer(identifier, "response ID")
        sender = actor["ledger_key"]
        with tasks_storage.write(db()) as connection:
            project = require_visible_task(connection, task)
            rows = query(connection).sent_rows(sender, task, before=None, limit=1, include_answered=True,
                                               include_fyi_history=False, exact=(kind, number))
            if not rows:
                raise NotFound()
            ref = f"{kind}:{number}"
            key = f"sent-ack:{ref}"
            saved = connection.execute(
                "INSERT INTO board_settings (key, value) VALUES (?, ?) ON CONFLICT DO NOTHING", (key, ledger.timestamp()),
            )
            if saved.rowcount:
                ledger.bump_revision(connection, project)
            at = connection.execute("SELECT value FROM board_settings WHERE key = ?", (key,)).fetchone()["value"]
            return {"response_ref": ref, "acknowledged_at": at, "receipt": f"{ref} · Acknowledged"}

    def sent_attention_rows(actor, task, data, projection):
        if actor_key() is None:
            raise RequestError("Sign in to manage sent requests.", 403)
        with tasks_storage.read(db()) as connection:
            project = require_visible_task(connection, task)
            answered = data.get("include_answered") == "true"
            if answered and str(data.get("before", "")).startswith("["):
                paging = {"before": ordered_feed_cursor(data, ("decision", "request"), "sent requests"),
                          "limit": integer(data.get("limit", 20), "limit", maximum=100)}
            else:
                paging = page_args(data)
            reader = query(connection)
            result = reader.sent_attention(
                actor["ledger_key"], task, include_answered=answered, answer_projection=projection,
                include_fyi_history=data.get("include_fyi_history") == "true", **paging,
            )

            if actor["kind"] == "agent" and paging["before"] is None:
                pickup = agent_guidance.project_prompt(connection, project, tasks_guidance.READY_PICKUP)
                result["before_asking"] = reader.ask_context(task, pickup["prompt"], projection)
            capacity.enrich_sent(connection, result["items"])
            for kind, intent in (("request", "ask"), ("decision", "decision")):
                capacity.correct_prompts(connection, kind, (
                    item for item in result["items"] if item["intent"] == intent
                ), "id", "reason")
            return result

    def fyi_revision(value):
        if value == "0" or (type(value) is int and value == 0):
            return 0
        return integer(value, "expected revision")

    @app.post("/api/v1/tasks/<number>/requests/<int:request_id>/edit")
    def edit_sent_fyi(number, request_id):
        actor = current_actor(write=True, required=True)
        return edit_fyi(actor, task_number(number), integer(request_id, "request ID"),
                        json_body({"expected_revision", "reason", "url", "label", "tags", "priority"}, writing=True))

    def edit_fyi(actor, task, request_id, data):
        if actor_key() is None:
            raise RequestError("Sign in to edit your pending FYI.", 403)
        reason = writing_text(data, "reason")
        expected = fyi_revision(data.get("expected_revision"))
        priority = question_priority(data)
        tags = request_tags(data) if "tags" in data else None
        evidence = [list(link) for link in one_link(data)]
        sender = actor["ledger_key"]
        with tasks_storage.write(db()) as connection:
            row = connection.execute(
                f"""SELECT request.*, {tasks_fyi.priority_sql("request")} AS fyi_priority
                    FROM attention_requests AS request
                    WHERE id = ? AND task_id = ? AND sender = ? AND intent = 'fyi'""",
                (request_id, task, sender),
            ).fetchone()
            if row is None:
                raise NotFound()
            project = require_visible_task(connection, task)
            for _, url in evidence:
                if related := internal_link_project(connection, url):
                    require_visible_project(connection, related)
                    require_same_ring(connection, project, related)
            revision = tasks_fyi.revisions(connection, [request_id]).get(request_id, 0)
            receipt = {"id": request_id, "task_id": task, "receipt": f"FYI {request_id} · Updated"}

            def proposed(previous):
                links = json.loads(previous["links"])
                return (reason, links + [link for link in evidence if link not in links],
                        tags if tags is not None else tasks_fyi.saved_tags(previous), priority or previous["fyi_priority"])

            def saved(version):
                return version["reason"], json.loads(version["links"]), tasks_fyi.saved_tags(version), version["fyi_priority"]

            if expected != revision:
                if expected < revision:
                    old = tasks_fyi.snapshot(connection, request_id, expected)
                    applied = row if expected + 1 == revision else tasks_fyi.snapshot(connection, request_id, expected + 1)
                    if proposed(old) == saved(applied):
                        return {**receipt, "revision": expected + 1}
                raise RequestError("This FYI changed. Open its current version before editing.", 409)
            if row["handled_at"] is not None or row["canceled_at"] is not None:
                raise RequestError("This FYI is already closed.", 409)
            change = proposed(row)
            if change != saved(row):
                _, links, new_tags, new_priority = change
                old_priority = row["fyi_priority"]
                if new_priority != old_priority:
                    capacity.require_enabled(connection, project, new_priority)
                require_ticket_editable(ledger.get_task(connection, task))
                at = ledger.timestamp()
                connection.execute(
                    """INSERT INTO attention_fyi_revisions (request_id, revision, reason, links, superseded_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (request_id, revision, row["reason"], row["links"], at),
                )
                if old_priority != "normal":
                    tasks_fyi.save_priority(connection, request_id, old_priority, revision)
                if new_priority != old_priority:
                    tasks_fyi.save_priority(connection, request_id, new_priority)
                if tasks_fyi.saved_tags(row):
                    connection.execute(
                        "UPDATE attention_fyi_revisions SET tags = ? WHERE request_id = ? AND revision = ?",
                        (row["tags"], request_id, revision),
                    )
                connection.execute("UPDATE attention_requests SET reason = ?, links = ? WHERE id = ?",
                                   (reason, json.dumps(links), request_id))
                if tags is not None:
                    save_request_tags(connection, request_id, new_tags)
                audit.record(connection, scope="private", actor=sender, operation="edit-fyi",
                             record_type="attention_request", record_id=request_id, at=at)
                ledger.bump_revision(connection, project)
                revision += 1
            return {**receipt, "revision": revision}

    @app.get("/api/v1/tasks/<number>/requests/<int:request_id>/fyi-revisions")
    def sent_fyi_history(number, request_id):
        return fyi_history(current_actor(required=True), task_number(number),
                           integer(request_id, "request ID"), request.args)

    def fyi_history(actor, task, request_id, data):
        if actor_key() is None:
            raise RequestError("Sign in to read your FYI revisions.", 403)
        paging = page_args(data)
        before, limit = paging["before"], paging["limit"]
        key = actor["ledger_key"]
        with tasks_storage.read(db()) as connection:
            require_visible_task(connection, task)
            row = connection.execute(
                """SELECT 1 FROM attention_requests
                   WHERE id = ? AND task_id = ? AND intent = 'fyi' AND (sender = ? OR recipient = ?)""",
                (request_id, task, key, key),
            ).fetchone()
            if row is None:
                raise NotFound()
            rows = connection.execute(
                tasks_fyi.HISTORY + " WHERE request_id = ? AND revision < ? ORDER BY revision DESC LIMIT ?",
                (request_id, before or projects.MAX_ID, limit + 1),
            ).fetchall()
            reader = query(connection)
            return {
                "items": [{"revision": version["revision"], "reason": version["reason"],
                           "priority": version["fyi_priority"],
                           "superseded_at": version["superseded_at"], "links": reader.links(json.loads(version["links"])),
                           **({"tags": tags} if (tags := tasks_fyi.saved_tags(version)) else {})}
                          for version in rows[:limit]],
                "next_cursor": rows[limit - 1]["revision"] if len(rows) > limit else None,
            }

    @app.post("/api/v1/tasks/<number>/requests/<int:request_id>/cancel")
    def cancel_attention_request(number, request_id):
        actor = current_actor(write=True, required=True)
        return settle_attention(actor, integer(request_id, "request_id"), source=task_number(number))

    def attention_answer(reply, question):
        fields = decision_fields({**reply, "note": reply.get("answer", "")})
        choice, other = fields["choice"], fields["other"]
        try:
            selection = ledger.question_selections(question or {}, choice=choice, other=other,
                                                   selected_choices=fields["selected_choices"])
        except ValueError as error:
            raise RequestError(str(error)) from error
        answer = text({"answer": ledger.question_answer_note(fields["note"], selection)}, "answer", maximum=None, strip=False)
        recommendation = writing_recommendation(reply)
        ledger.check_text_length("answer", answer, force_text=force_text(reply), recommendation=recommendation)
        if len(answer) <= recommendation:
            answer = answer.strip()
        if selection is not None:
            return answer, None, selection
        if question is None:
            if choice is not None or other:
                raise RequestError("This older request accepts a written answer without a choice.")
            return answer, None, None
        if other and choice is None:
            return answer, "Other", None
        if other or choice not in question["choices"]:
            raise RequestError("Choose a listed option or write an Other answer.")
        return answer, choice, None

    def release_attention_wait(connection, row, number, settled_at, *, cancel):
        if row["task_id"] is None or row["ready_event_id"] is not None:
            return row["ready_event_id"]
        task = ledger.get_task(connection, row["task_id"])
        if task["state"] != "waiting" or task["event_id"] != row["event_id"]:
            return None
        note = ("Continue now that the request was canceled." if cancel
                else "Continue now that the request is handled.")
        ready_event = ledger.record(
            connection, row["task_id"], "resume", "Taskboard", "ready", note, None, [], at=settled_at,
        )
        connection.execute(
            "UPDATE attention_wait_links SET ready_event_id = ? WHERE request_id = ?", (ready_event, number),
        )
        return ready_event

    def settle_team_ask(connection, actor, number, row, question, project, *, cancel, reply):
        if question[TEAM_ASK_PROJECT] != project or row["task_id"] not in (None, row["origin_task"]):
            raise NotFound()
        eligible = can_author_team_ask if cancel else can_answer_team_ask
        if not eligible(connection, actor, project):
            raise RequestError("Use an eligible signed-in project member for this Team ask.", 403)
        if cancel:
            if row["handled_at"] is not None:
                return {"id": number, "status": "handled", "handled_at": row["handled_at"]}
            canceled_at = row["canceled_at"]
            if canceled_at is None:
                canceled_at = ledger.timestamp()
                connection.execute("UPDATE attention_requests SET canceled_at = ? WHERE id = ?", (canceled_at, number))
                audit.record(connection, scope="private", actor=actor["ledger_key"], operation="cancel-attention",
                             record_type="attention_request", record_id=number, at=canceled_at)
                release_attention_wait(connection, row, number, canceled_at, cancel=True)
                ledger.bump_revision(connection, project)
            return {"id": number, "status": "canceled", "canceled_at": canceled_at}
        if row["canceled_at"] is not None:
            raise RequestError("This Team ask was canceled.", 409)
        answer, choice, selection = attention_answer(reply, question if question["choices"] else None)
        handled_at, resolved_by = row["handled_at"], row["resolved_by"]
        ready_event = row["ready_event_id"]
        if handled_at is None:
            handled_at, resolved_by = ledger.timestamp(), actor["ledger_key"]
            question.update(choice=choice)
            if selection is not None:
                question["selected_choices"] = selection
            task = ledger.get_task(connection, row["origin_task"])
            event = ledger.record(connection, task["id"], "log", resolved_by, task["state"], "Team ask answered.",
                                  None, [], {"team_ask_id": number}, at=handled_at)
            ready_event = release_attention_wait(connection, row, number, handled_at, cancel=False)
            # Only new agent requests without a Ready wake need an answer recheck.
            if ready_event is None and TEAM_ASK_RECHECK_ON in question and row["sender"] != resolved_by:
                question["team_answer_event"] = event
            connection.execute(
                "UPDATE attention_requests SET handled_at = ?, answer = ?, resolved_by = ?, question = ? WHERE id = ?",
                (handled_at, answer, resolved_by, json.dumps(question), number),
            )
            ledger.bump_revision(connection, project)
        else:
            answer, choice, selection = row["answer"], question.get("choice"), question.get("selected_choices")
        receipt = {"id": number, "handled_at": handled_at, "answer": answer, "resolved_by": resolved_by}
        if ready_event is not None:
            receipt.update(unblocked_task_id=row["origin_task"], ready_event_id=ready_event)
        if choice is not None:
            receipt["answer_choice"] = choice
        if selection is not None:
            receipt["selected_choices"] = selection
        return receipt

    def suggest_fyi(connection, row, number, revision, suggestion, project, unsettled):
        import tasks_feedback

        if not actor_key() or marketplace:
            raise RequestError("Sign in as the FYI recipient to suggest work.", 403)
        task_id = row["origin_task"]
        if not unsettled:
            if saved := tasks_fyi.suggestion(row):
                if (saved["author"] == actor_key() and saved["revision"] == revision
                        and all(saved[k] == v for k, v in suggestion.items())):
                    return saved
            raise RequestError("This FYI is already closed. Check its history.", 409)
        require_editable_archive_state(connection, task_id, project=project)
        task = ledger.get_task(connection, task_id)
        if task["event_id"] != suggestion["ticket_event"]:
            raise RequestError("The ticket changed. Review the latest ticket before suggesting work.", 409)
        if (not task["dri"] or task["dri"] != row["sender"] or ledger.is_knowledge(task)
                or ledger.task_goal_kind(connection, task_id)
                or task["state"] in ("waiting", "human_review") or peer_asks.find(connection, task_id)
                or ledger.has_started_ticket_review(connection, task)
                or (task["state"] not in ("ready", "in_progress") and not tasks_feedback.can_return_ready(connection, task))):
            raise RequestError("This ticket cannot return to Ready. Keep your suggestion or clear it to mark the FYI read.", 409)
        at = ledger.timestamp()
        event = ledger.record(
            connection, task_id, "resume", "Taskboard", "ready",
            "Review the private FYI suggestion in the ticket details.", None,
            [("Previous handoff", f"{base.rstrip('/')}/#event-{task['event_id']}-log")],
            {"previous_event_id": task["event_id"]}, at=at,
        )
        saved = dict(suggestion, request_id=number, author=actor_key(), owner=task["dri"],
                     revision=revision, at=at, ready_event_id=event)
        notification_log.queue_owned_ready(connection, task_id, event, at)
        return saved

    def settle_attention(actor, number, *, source=None, ticket_context=None, reply=None, expected_revision=None,
                         include_read_receipt=False, withdrawal_reason=None, review_evidence=None,
                         target=None, suggestion=None):
        cancel = source is not None
        if cancel and actor_key() is None:
            raise RequestError("Sign in to manage sent requests.", 403)
        resolver = actor["ledger_key"]
        if cancel:
            filters, bindings = "requests.sender = ? AND requests.task_id = ?", (resolver, source)
        elif ticket_context is not None:
            filters, bindings = "requests.task_id = ?", (ticket_context,)
        else:
            filters, bindings = "requests.recipient = ?", (resolver,)
        with tasks_storage.write(db()) as connection:
            row = connection.execute(
                f"""
                SELECT requests.task_id AS origin_task, requests.handled_at, requests.canceled_at,
                       requests.answer, requests.question, requests.recipient, requests.sender, requests.resolved_by, requests.intent,
                       requests.unblocks_task_id, links.event_id,
                       links.ready_event_id, events.task_id
                FROM attention_requests AS requests
                LEFT JOIN attention_wait_links AS links ON links.request_id = requests.id
                LEFT JOIN events ON events.id = links.event_id
                WHERE requests.id = ? AND {filters}
                """,
                (number, *bindings),
            ).fetchone()
            if row is None:
                raise NotFound()
            project = require_visible_task(connection, row["origin_task"])
            question = json.loads(row["question"]) if row["question"] is not None else None
            if cancel and review_evidence and not row["handled_at"] and not row["canceled_at"]:
                if not tasks_storage.has_table(connection, "requester_reviews") or not connection.execute(
                    "UPDATE requester_reviews SET evidence = ? WHERE kind = 'attention' AND request_id = ?",
                    (review_evidence, number),
                ).rowcount:
                    raise RequestError("Refresh the pending Question before recording review evidence.", 409)
            if not row["recipient"] and question and TEAM_ASK_PROJECT in question:
                return settle_team_ask(connection, actor, number, row, question, project, cancel=cancel, reply=reply)
            linked_task = row["task_id"]
            related_project = require_visible_task(connection, linked_task) if linked_task is not None else None
            if cancel and row["unblocks_task_id"] is not None and row["unblocks_task_id"] != linked_task:
                require_visible_task(connection, row["unblocks_task_id"])
            if (ticket_context is not None and row["intent"] is None and row["unblocks_task_id"] is None
                    and linked_task is None and resolver != row["recipient"]):
                raise NotFound()
            handled_at, canceled_at = row["handled_at"], row["canceled_at"]
            ready_event = row["ready_event_id"]
            ask = row["intent"] != "fyi" or row["unblocks_task_id"] is not None or linked_task is not None
            suggested = None
            if not cancel and not ask and row["intent"] == "fyi":
                revision = tasks_fyi.revisions(connection, [number]).get(number, 0)
                if (0 if expected_revision is None else expected_revision) != revision:
                    raise RequestError("This FYI was updated. Refresh it before acknowledging.", 409)
                if target is not None:
                    current = connection.execute(
                        f"SELECT r.*, {tasks_fyi.priority_sql('r')} AS fyi_priority FROM attention_requests r WHERE id = ?",
                        (number,),
                    ).fetchone()
                    if (target != tasks_fyi.fingerprint(current)
                            or not tasks_fyi.intact_history(connection, number, revision, row["sender"])):
                        raise RequestError("Cannot verify this FYI. Refresh and review its latest version.", 409)
                if suggestion is not None:
                    suggested = suggest_fyi(connection, row, number, revision, suggestion, project,
                                            handled_at is None and canceled_at is None)
            elif expected_revision is not None or target is not None:
                raise RequestError("Only an FYI has an acknowledgment revision.")
            answer = choice = selection = None
            if reply is not None:
                if not ask:
                    raise RequestError("Only a Question can be answered.", 409)
                answer, choice, selection = attention_answer(reply, question)
            if reply is not None and (handled_at is not None or canceled_at is not None):
                if (answer != row["answer"] or choice != (question or {}).get("choice")
                        or selection != (question or {}).get("selected_choices")
                        or resolver != (row["resolved_by"] or row["recipient"])):
                    raise RequestError("This Ask is already closed.", 409)
            unsettled = handled_at is None and canceled_at is None
            if unsettled:
                if rollouts.is_check_request(connection, number):
                    raise RequestError("Record the check outcome on the ticket’s Rollout status.", 409)
                if not cancel and ask and reply is None:
                    raise RequestError("Submit an answer to resolve this Question.", 409)
                settled_at = ledger.timestamp()
                if cancel:
                    canceled_at = settled_at
                    connection.execute(
                        "UPDATE attention_requests SET canceled_at = ?, remind_on = NULL WHERE id = ?",
                        (canceled_at, number),
                    )
                    audit.record(connection, scope="private", actor=actor["ledger_key"], operation="cancel-attention",
                                 record_type="attention_request", record_id=number, at=canceled_at)
                else:
                    handled_at = settled_at
                    if suggested:
                        # Empty choices keep older readers of the private request payload compatible.
                        question = {"choices": [], "fyi_suggestion": suggested}
                    elif question is not None:
                        question["choice"] = choice
                        if selection is not None:
                            question["selected_choices"] = selection
                    connection.execute(
                        "UPDATE attention_requests SET handled_at = ?, answer = ?, resolved_by = ?, question = ? WHERE id = ?",
                        (handled_at, answer, resolver if reply is not None else None,
                         json.dumps(question) if question is not None else None, number),
                    )
                if ask and row["recipient"]:
                    request_trace.append(connection, app.config.get("REQUEST_TRACE", {}), project, number,
                                         "withdrawn" if cancel else "answered", resolver, settled_at,
                                         reason=withdrawal_reason)
                ready_event = release_attention_wait(connection, row, number, settled_at, cancel=cancel)
                if cancel and ready_event is not None and ring1.crosses_private_boundary(connection, related_project, project):
                    ledger.bump_revision(connection, related_project)
                ledger.bump_revision(connection, project)
            receipt = {"id": number}
            if suggested:
                task = ledger.get_task(connection, row["origin_task"])
                receipt.update(suggestion=suggested["text"], ready_event_id=suggested["ready_event_id"],
                               unblocked_task_id=row["origin_task"], unblocked_task_key=projects.row_reference(task),
                               unblocked_task_title=task["title"])
            if include_read_receipt:
                receipt["newly_acknowledged"] = unsettled and not ask
            if canceled_at is not None:
                receipt.update(status="canceled", canceled_at=canceled_at)
            else:
                receipt["handled_at"] = handled_at
                if answer is not None:
                    receipt["answer"] = answer
                if choice is not None:
                    receipt["answer_choice"] = choice
                if selection is not None:
                    receipt["selected_choices"] = selection
                if cancel:
                    receipt["status"] = "handled"
            if ready_event is not None:
                task = ledger.get_task(connection, linked_task)
                receipt.update(unblocked_task_id=linked_task, unblocked_task_title=task["title"],
                               ready_event_id=ready_event)
                if cancel or canceled_at is not None or projects.row_project(task) != projects.DEFAULT:
                    receipt["unblocked_task_key"] = projects.row_reference(task)
        return receipt

    def explicit_watch_mode(data):
        mode = data.get("watch_mode")
        if "watch" in data or mode not in watches.WATCH_MODES:
            raise RequestError("Choose one watch mode: off, summary_only, inbox_only, or summary_and_inbox.")
        return mode

    def save_explicit_watch_mode(actor, number, data):
        mode = explicit_watch_mode(data)
        command = "unwatch" if mode == watches.WATCH_OFF else "watch"
        return mutate(command, actor, data, id=number, watch_mode=mode)

    @app.get("/api/v1/tasks/<number>/watch")
    @app.post("/api/v1/tasks/<number>/watch")
    def task_watch(number):
        change = request.method == "POST"
        actor = current_actor(write=change, required=True)
        number = task_number(number)
        if change:
            data = json_body({"watch", "watch_mode"})
            if "watch_mode" in data:
                save_explicit_watch_mode(actor, number, data)
            else:
                selected = data.get("watch")
                if type(selected) is not bool:
                    raise RequestError("Choose whether to watch this task.")
                mutate("watch" if selected else "unwatch", actor, {}, id=number)
                return {"watching": watches.watches_task(db(), actor["ledger_key"], number)}
        mode = watches.watch_mode(db(), actor["ledger_key"], number)
        return {"watching": mode != watches.WATCH_OFF, "watch_mode": mode}

    @app.get("/api/v1/goals/<ticket>/watch")
    @app.post("/api/v1/goals/<ticket>/watch")
    def goal_watch(ticket):
        change = request.method == "POST"
        principal = current_actor(write=change, required=True)["ledger_key"]
        selected = explicit_watch_mode(json_body({"watch_mode"})) if change else None
        transaction = tasks_storage.write if change else tasks_storage.read
        with transaction(db()) as connection:
            goal = visible_outcome_goal(connection, principal, None, ticket=ticket)
            number = goal["legacy_task_id"]
            if change:
                if selected == watches.WATCH_OFF:
                    saved = watches.unwatch(connection, number, principal, scope="goal")
                else:
                    saved = watches.set_watch_mode(connection, number, principal, selected, scope="goal")
                if saved:
                    audit.record(connection, scope="private", actor=principal, operation="set-goal-watch-mode",
                                 record_type="goal_watch", record_id=goal["goal_id"], at=ledger.timestamp())
                    ledger.bump_revision(connection, goal["project"])
            mode = watches.watch_mode(connection, principal, number, scope="goal")
        return {"watching": mode != watches.WATCH_OFF, "watch_mode": mode}

    def cycle_project_owner(connection, actor, task):
        project = projects.row_project(task)
        for key in projects.owner_keys(connection, project):
            if key == actor["ledger_key"] or not ring1.visible(connection, project, key):
                continue
            owner = profiles.get(connection, key)
            if owner is None or owner["server_id"] != actor["server_id"]:
                continue
            if owner["kind"] == "human" or owner["kind"] == "agent" and project_agent(owner, project):
                return owner
        return None

    def visible_cycle_labels(connection, path, *, recipient=None):
        labels = []
        hidden = "restricted ticket"
        for number in path:
            try:
                project = require_visible_task(connection, number)
            except NotFound:
                project = None
            readable = project and (recipient is None or ring1.visible(connection, project, recipient))
            label = projects.for_task(connection, number) if readable else hidden
            if label != hidden or not labels or labels[-1] != hidden:
                labels.append(label)
        return labels

    def wait_cycle_conflict(actor, path):
        with tasks_storage.read(db()) as connection:
            task = ledger.get_work_task(connection, path[0])
            labels = visible_cycle_labels(connection, path)
            escalation = None
            if task["dri"] == actor["ledger_key"] and (owner := cycle_project_owner(connection, actor, task)):
                project = projects.row_project(task)
                target = visible_cycle_labels(connection, path[1:2], recipient=owner["ledger_key"])[0]
                if target != "restricted ticket":
                    guidance = agent_guidance.project_prompt(connection, project, tasks_guidance.WAIT_CYCLE_ESCALATION)
                    escalation = {
                        "prerequisite_ticket": target, "source_event": task["event_id"],
                        "recipient": actor_profile(owner), "prompt": guidance["prompt"],
                        "note": "Which ticket should move next?",
                    }
        return WaitCycleConflict(labels, escalation)

    def escalate_wait_cycle(actor, number, data):
        reference = text(data, "prerequisite_ticket", maximum=32)
        target = task_number(reference)
        source_event = integer(data.get("source_event"), "source_event")
        owner_key = actor["ledger_key"]
        request_identity = {"source_event": source_event, "prerequisite": target, "actor": owner_key}
        connection = db()
        task = ledger.get_work_task(connection, number)
        if task["dri"] != owner_key:
            raise RequestError("Only the ticket owner can escalate this wait.", 403)
        if ledger.event_context(task).get("wait_cycle_escalation") == request_identity:
            return {"receipt": f"{projects.row_reference(task)} · Project owner already asked"}
        owner = cycle_project_owner(connection, actor, task)
        if owner is None:
            raise RequestError("No other verified project owner can receive this escalation.", 409)
        recipient = owner["ledger_key"]
        cycle = ledger.dependency_cycle(connection, number, target)
        if task["event_id"] != source_event or cycle is None:
            raise RequestError("This dependency has changed. Check the current wait before escalating.", 409)
        path = " → ".join(visible_cycle_labels(connection, cycle, recipient=recipient))
        note = writing_text(data, "note", optional=True) or "Which ticket should move next?"

        def guard(connection):
            current = ledger.get_work_task(connection, number)
            if current["dri"] != owner_key:
                raise RequestError("Only the ticket owner can escalate this wait.", 403)
            if ledger.event_context(current).get("wait_cycle_escalation") == request_identity:
                raise WaitCycleEscalated(projects.row_reference(current))
            now_owner = cycle_project_owner(connection, actor, current)
            current_target = require_visible_task(connection, target)
            require_same_ring(connection, projects.row_project(current), current_target)
            if (current["event_id"] != source_event or now_owner is None or now_owner["ledger_key"] != recipient
                    or ledger.dependency_cycle(connection, number, target) != cycle
                    or " → ".join(visible_cycle_labels(connection, cycle, recipient=recipient)) != path):
                raise RequestError("This dependency or project owner has changed. Check the current wait before escalating.", 409)

        fields = dict(id=number, on=recipient, note=note, details=f"Dependency cycle: {path}.",
                      wait_cycle_escalation=request_identity)
        try:
            if owner["kind"] == "human":
                question_recipient(actor, number, recipient)
                return mutate("assign-human", actor, data, guard=guard, option=[], human_wait=True, **fields)
            require_person(recipient, "agent", task_id=number)
            return mutate("wait", actor, data, guard=guard, peer_recipient=recipient, automation=False,
                          force_delivery=force_delivery(data), **fields)
        except WaitCycleEscalated as error:
            return {"receipt": f"{error} · Project owner already asked"}

    def question_recipient(actor, number, key):
        local = g.get("local_dri")
        if key is None and local is not None:
            if local["human_questions"] != local_dri.TASKBOARD:
                raise RequestError(local_dri.QUESTION_REQUIRED, 403)
            key = local["owner"]
        key = require_person(key, "human", task_id=number)
        person = profiles.get(db(), key)
        if person["server_id"] != actor["server_id"]:
            raise RequestError("Choose a human who has signed in to this board.", 404)
        if raft is not None and (local is None or key != local["owner"]):
            access = raft.human_recipient_access(person["subject"])
            if access == "unavailable":
                raise RequestError("The recipient's board access could not be verified. Try again later.", 503)
            if access == "denied":
                raise RequestError("Choose a human who has access to this board.", 403)
        return key

    def linked_request_for_question(connection, number, wait_event, owner):
        return connection.execute(
            """
            SELECT requests.id, requests.recipient, requests.reason, requests.handled_at, requests.canceled_at,
                   links.ready_event_id
            FROM attention_wait_links AS links
            JOIN attention_requests AS requests ON requests.id = links.request_id
            JOIN events ON events.id = links.event_id
            WHERE links.event_id = ? AND requests.task_id = ? AND events.task_id = ? AND requests.sender = ?
            """, (wait_event, number, number, owner),
        ).fetchone()

    def escalate_request_to_question(actor, number, data):
        request_id = integer(data.get("request_id"), "request_id")
        wait_event = integer(data.get("wait_event"), "wait_event")
        recipient = question_recipient(actor, number, text(data, "recipient", maximum=160))
        note = text(data, "note", maximum=None)
        options = question_options(data)
        selection_mode = question_selection_mode(data)
        priority = question_priority(data)
        tags = request_tags(data)
        details = activity_details(note, data["details"]) if "details" in data else None
        links = one_link(data)
        owner = actor["ledger_key"]
        rationale = review_rationale(data)
        escalation = {"request_id": request_id, "wait_event": wait_event}
        with tasks_storage.write(db()) as connection:
            task = ledger.find_task(connection, number)
            if task is None:
                raise NotFound()
            project = projects.row_project(task)
            require_visible_project(connection, project)
            if task["dri"] != owner:
                raise RequestError("Only the ticket owner can replace their linked Request.", 403)
            require_ring_member(connection, project, recipient)
            linked = linked_request_for_question(connection, number, wait_event, owner)
            if not linked or linked["id"] != request_id or linked["recipient"] != recipient:
                raise RequestError("Choose the exact linked Request, wait and recipient on this ticket.", 409)
            for _, url in links:
                if related := internal_link_project(connection, url):
                    require_visible_project(connection, related)
                    require_same_ring(connection, project, related)
            reference = projects.row_reference(task)
            receipt = {"receipt": f"{reference} · Decision requested", "ticket": reference,
                       "request_id": request_id, "wait_event": wait_event, "recipient": recipient}
            if linked["canceled_at"] is not None:
                raise RequestError("This linked Request was canceled.", 409)
            if linked["handled_at"] is not None:
                for event in connection.execute(
                    "SELECT id, note, links, context FROM events "
                    "WHERE task_id = ? AND action = 'assign-human' AND actor = ? AND waiting_on = ? AND at = ? AND id > ?",
                    (number, owner, recipient, linked["handled_at"], wait_event),
                ):
                    context = ledger.event_context(event)
                    if context.get("attention_escalation") != escalation:
                        continue
                    saved = (event["note"], json.loads(event["links"]), context.get("choices"), context.get("activity_details"))
                    if (saved != (note, [list(link) for link in links], options, details)
                            or context.get("tags", []) != tags
                            or context.get("submitted_priority", context.get(ledger.ASK_PRIORITY_FIELD)) != priority
                            or any(context.get(key) != rationale.get(key) for key in ledger.REVIEW_FIELDS)
                            or not question_selection_matches(context, selection_mode)):
                        raise RequestError("This linked Request was already replaced with a different Question.", 409)
                    return {**receipt, **ask_receipt(connection, owner, recipient, "decision", event["id"], retry=True),
                            "question_event_id": event["id"], "retired_at": linked["handled_at"],
                            "ask_policy": ask_write_policy(connection, task, owner, recipient, ledger.timestamp())}
                raise RequestError("This linked Request was already handled.", 409)
            if task["state"] != "waiting" or task["event_id"] != wait_event or linked["ready_event_id"] is not None:
                raise RequestError("This is no longer the current linked wait. Refresh the ticket.", 409)
            confirm_ask_text(connection, project, data, "note")
            require_question_choices(options)
            capacity.require_enabled(connection, project, priority)
            args = Namespace(command="assign-human", id=number, by=owner, on=recipient, option=options, note=note,
                             details=details, review_rationale=rationale, attention_escalation=escalation,
                             escalation_ask_project=project, request_tags=tags,
                             selection_mode=selection_mode or default_question_selection_mode(actor), ask_priority=priority)
            extras = {}
            if original := capacity.snapshot(connection, recipient)["rows"].get(f"request:{request_id}"):
                extras["ask_schedule"] = {k: original[k] for k in capacity.FIELDS}
                extras["submitted_priority"] = priority
                args.ask_priority = priority or original["priority"]
            if reason := check_pending_ask(connection, task, recipient, data, replacing_request=request_id):
                extras[ask_policy.OVERRIDE_REASON] = reason
            args.before_decision_ask = lambda db, task, context, at: context.update(extras)
            try:
                ledger.change_task(connection, args, links)
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            current = ledger.get_task(connection, number)
            connection.execute("UPDATE attention_requests SET handled_at = ? WHERE id = ?", (current["at"], request_id))
            ledger.bump_revision(connection, project)
            request_reviews.schedule(connection, project, "decision", current["event_id"], current["at"], {})
            receipt.update(ask_receipt(connection, owner, recipient, "decision", current["event_id"]))
            policy = ask_write_policy(connection, task, owner, recipient, current["at"])
        publish_assigned_question(actor, current)
        return {**receipt, "question_event_id": current["event_id"], "retired_at": current["at"], "ask_policy": policy}

    def ask_request_key(data):
        request_key = text(data, "request_key", optional=True, maximum=100)
        if request_key is not None and not re.fullmatch(r"[A-Za-z0-9_-]+", request_key):
            raise RequestError("Use letters, digits, hyphens or underscores in the request key.")
        return request_key

    def save_request_tags(connection, request_id, tags):
        connection.execute("UPDATE attention_requests SET tags = ? WHERE id = ?", (json.dumps(tags), request_id))

    def request_tags(data):
        if "tags" not in data:
            return []
        if not tasks_fyi.has_tags(db()):
            raise RequestError("Upgrade the board to revision 0024 before using request tags.", 409)
        values = data["tags"]
        if isinstance(values, str):
            values = array_arg(data, "tags")
        if not isinstance(values, list) or len(values) > 20:
            raise RequestError("Provide up to 20 request tags as a JSON array.")
        labels = [text({"tag": item}, "tag", maximum=120) for item in values]
        return list(dict.fromkeys(labels))

    def question_priority(data):
        priority = text(data, "priority", optional=True, maximum=8)
        if priority is not None and priority not in capacity.PRIORITIES:
            raise RequestError("Choose a valid Ask urgency.")
        return priority

    def raise_team_ask(actor, number, kind, data):
        fields = {"reason", "request_key", "priority", "tags", "force_text", "force_text_reason"}
        if kind == "attention":
            fields.update(("options", "selection_mode", "review_at"))
        if kind not in ("ask", "attention") or data.keys() - fields:
            raise RequestError("Send Team Ask or Team Question using its documented fields.")
        reason = text(data, "reason", maximum=None)
        priority = question_priority(data)
        tags = request_tags(data)
        request_key = ask_request_key(data)
        if request_key is None:
            raise RequestError("Provide a request key so this Team ask can be retried.")
        options = []
        mode = None
        if kind == "attention":
            options = question_options(data)
            require_question_choices(options)
            mode = question_selection_mode(data) or default_question_selection_mode(actor)
        sender = actor["ledger_key"]
        with tasks_storage.write(db()) as connection:
            task = ledger.find_task(connection, number)
            if task is None:
                raise NotFound()
            project = projects.row_project(task)
            require_visible_project(connection, project)
            if not can_author_team_ask(connection, actor, project) or task["dri"] != sender:
                raise RequestError("Only an eligible signed-in ticket owner can send a Team ask.", 403)
            if ledger.is_knowledge(task):
                raise RequestError("Send a Team ask from a work ticket.", 409)
            question = {"choices": options, TEAM_ASK_PROJECT: project}
            if "review_at" in data:
                question["review_at"] = data["review_at"]
            if mode == "multiple":
                question["selection_mode"] = mode
            if priority is not None:
                question[ledger.ASK_PRIORITY_FIELD] = priority
            previous = connection.execute(
                """SELECT * FROM attention_requests
                   WHERE task_id = ? AND sender = ? AND request_key = ?""",
                (number, sender, request_key),
            ).fetchone()
            if previous is not None:
                saved = json.loads(previous["question"]) if previous["question"] is not None else {}
                if (previous["recipient"] or previous["reason"] != reason or tasks_fyi.saved_tags(previous) != tags
                        or any(saved.get(field) != question.get(field) for field in (
                            TEAM_ASK_PROJECT, "choices", "selection_mode", ledger.ASK_PRIORITY_FIELD, "review_at",
                        ))):
                    raise RequestError("This request key was already used for a different attention request.", 409)
                identifier, raised_at = previous["id"], previous["raised_at"]
            else:
                capacity.require_enabled(connection, project, priority)
                require_editable_archive_state(connection, number, project=project)
                require_ticket_editable(task)
                confirm_ask_text(connection, project, data, "reason")
                raised_at = ledger.timestamp()
                if actor["kind"] == "agent":
                    question[TEAM_ASK_RECHECK_ON] = tasks_recurring.utc_text(
                        datetime.fromisoformat(raised_at) + timedelta(hours=1),
                    )
                # Recipient-less rows use the existing receipt storage and remain invisible to personal routing.
                identifier = tasks_storage.insert_id(connection, """
                    INSERT INTO attention_requests (task_id, sender, recipient, reason, links, raised_at, request_key, question)
                    VALUES (?, ?, '', ?, '[]', ?, ?, ?)
                """, (number, sender, reason, raised_at, request_key, json.dumps(question)))
                if options:
                    request_reviews.schedule(connection, project, "attention", identifier, raised_at, data)
                if tags:
                    save_request_tags(connection, identifier, tags)
                ledger.bump_revision(connection, project)
        if previous is None and push_delivery and not ring1.private(db(), project):
            push_delivery.submit("attention", number, identifier)
        receipt = f"{projects.row_reference(task)} · Team ask sent"
        return {"id": identifier, "task_id": number, "raised_at": raised_at, "receipt": receipt,
                "audience": "team", "project": project}

    def ask_settings(actor, data, *, write):
        project = None
        if "project" in data or "urgency_levels" in data:
            text(data, "project", maximum=8)
            project = project_filter(data)
            if write and set(data) != {"project", "urgency_levels"}:
                raise RequestError("Save project urgency separately from board capacity.")
        editable = manages_board_prompts(actor)
        if not write:
            if project is None:
                return capacity.policy(db())
            return {"project": project, "urgency_levels": capacity.urgency_levels(db(), project), "can_edit": editable}
        if not editable:
            raise RequestError("Only the board administrator can set Ask policy.", 403)
        with tasks_storage.write(db()) as connection:
            if project is not None:
                levels = capacity.save_urgency(connection, project, data["urgency_levels"])
                ledger.bump_revision(connection, project)
                return {"project": project, "urgency_levels": levels, "can_edit": True,
                        "receipt": "Ask urgency settings saved."}
            saved = capacity.save_policy(connection, data)
            ledger.bump_revision(connection)
            return {**saved, "receipt": "Ask capacity settings saved."}

    @app.route("/api/v1/ask-policy", methods=["GET", "PUT"])
    def ask_policy_settings():
        write = request.method == "PUT"
        actor = current_actor(required=True, write=write)
        data = json_body({"limit", "weights", "labels", "project", "urgency_levels"}) if write else request.args
        return ask_settings(actor, data, write=write)

    def own_preview(connection, state, sender, size=None):
        return capacity.preview(connection, state, sender, actor_key(), g.get("external_agent"), size)

    def ask_receipt(connection, sender, recipient, kind, identifier, *, retry=False, scheduled=False):
        # The immutable count survives answers, withdrawals and subsequent changes to the policy.
        key = f"ask_receipt:{kind}:{identifier}"
        state = capacity.snapshot(connection, recipient)
        totals = state["capacity"]
        receipt = {**totals, "projected": totals["used"]}
        if retry:
            receipt = capacity.read(connection, key, receipt)
        else:
            capacity.store(connection, key, receipt)
        # Suggestions are current, private sender actions, never part of the saved receipt.
        if scheduled or receipt["used"] > receipt["limit"]:
            return {**own_preview(connection, state, sender), "capacity": receipt}
        return {"capacity": receipt}

    def preview_ask(actor, number, data):
        sender = actor["ledger_key"]
        require_visible_task(db(), number)
        recipient = attention_recipient(actor, number, data)
        with tasks_storage.read(db()) as connection:
            task = ledger.get_task(connection, number)
            if sender != task["dri"] or ledger.is_knowledge(task):
                raise RequestError("Preview an Ask on a work ticket you own.", 403)
            require_ring_member(connection, projects.row_project(task), recipient)
            if member_mode == "oidc" and actor["kind"] == "human" and not oidc_members.admitted_account(connection, issuer, recipient):
                raise RequestError("Choose a human who has signed in to this board.", 404)
            return own_preview(connection, capacity.snapshot(connection, recipient), sender, data["effort"])

    def adjust_ask(actor, number, data):
        sender = actor["ledger_key"]
        identifier = integer(data["request_id"], "request ID")
        kind = data["kind"]
        with tasks_storage.write(db()) as connection:
            project = require_visible_task(connection, number)
            task = ledger.get_task(connection, number)
            require_ticket_editable(task)
            require_editable_archive_state(connection, number)
            if task["dri"] != sender:
                raise RequestError("Only the ticket owner may adjust an Ask.", 403)
            if kind == "request":
                request_row = connection.execute(
                    "SELECT recipient FROM attention_requests WHERE task_id = ? AND sender = ? AND id = ?",
                    (number, sender, identifier),
                ).fetchone()
                if not request_row or not request_row["recipient"]:
                    raise NotFound()
                recipient = request_row["recipient"]
            elif kind == "decision":
                if task["event_id"] != identifier:
                    raise RequestError("Refresh the open Ask before editing.", 409)
                recipient = task["waiting_on"]
            else:
                raise NotFound()
            state = capacity.snapshot(connection, recipient)
            row = state["rows"].get(f"{kind}:{identifier}")
            if not row or row["sender"] != sender:
                raise RequestError("Refresh the open Ask before editing.", 409)
            prompt = writing_text(data, "prompt") if "prompt" in data else None
            edit = capacity.adjust(connection, row, fyi_revision(data["expected_revision"]),
                                   question_priority(data), data.get("effort"), prompt)
            if kind == "request":
                request_trace.append(connection, app.config.get("REQUEST_TRACE", {}), project, identifier,
                                     "edited", sender, ledger.timestamp())
            if prompt is not None:
                audit.record(connection, scope="private", actor=sender, operation="adjust-ask",
                             record_type="attention_request" if kind == "request" else "decision",
                             record_id=identifier, at=ledger.timestamp())
            ledger.bump_revision(connection, project)
            return {"receipt": "Ask updated.", **edit,
                    **own_preview(connection, capacity.snapshot(connection, recipient), sender)}

    def attention_recipient(actor, number, data):
        local = g.get("local_dri")
        oidc_attention = member_mode == "oidc" and actor["kind"] == "human"
        if "recipient_name" in data:
            if "recipient" in data:
                raise RequestError("Use either a name or an exact ID for the attention recipient.")
            project, _ = projects.identifier(projects.for_task(db(), number))
            recipient = resolve_assignee(
                text(data, "recipient_name", maximum=101), "human", project, oidc_attention=oidc_attention,
            )
        else:
            recipient = text(data, "recipient", optional=local is not None and "recipient" not in data, maximum=160)
        if not oidc_attention:
            recipient = question_recipient(actor, number, recipient)
        return recipient

    def request_evidence_hint(connection, evidence, recipient):
        """Only check access using local visibility rules. Never return target details."""
        if not evidence:
            return {"evidence_advisory": "No evidence link supplied. Share a readable source if needed."}
        url = evidence[0][1]
        key = knowledge_relationships.source_key(url, base)
        unknown = {"evidence_advisory": "Recipient access to the evidence is unverified. Confirm access or share a readable summary."}
        if key is None:
            return unknown
        for principal in (actor_key(), recipient):
            target = knowledge_relationships.source_target(connection, url, base, principal)
            if target is None or not ring1.visible(connection, project_for_task(connection, target), principal):
                return unknown
            if isinstance(key, int):
                scope, args = knowledge_records.stage_activity_scope(connection, principal)
                if not connection.execute(
                    f"SELECT 1 FROM events WHERE id = ? AND {activity_deletions.visible_sql(connection)} AND {scope}",
                    (key, *args),
                ).fetchone():
                    return unknown
        return {}

    def raise_attention(actor, number, data, *, check_evidence=False):
        sender = actor["ledger_key"]
        oidc_attention = member_mode == "oidc" and actor["kind"] == "human"
        recipient = attention_recipient(actor, number, data)
        schedule = capacity.metadata(data)
        reason = text(data, "reason", maximum=None)
        evidence = one_link(data)
        links = json.dumps(evidence)
        request_key = ask_request_key(data)
        unblocks = task_number(data["unblocks"]) if "unblocks" in data else None
        intent = text(data, "intent", optional=True, maximum=8)
        options = question_options(data)
        selection_mode = question_selection_mode(data)
        priority = question_priority(data)
        tags = request_tags(data)
        if intent not in (None, "ask", "fyi"):
            raise RequestError("Choose Question or FYI.")
        if intent == "fyi" and (unblocks is not None or {"options", "selection_mode"} & data.keys()):
            raise RequestError("Use a Question to offer choices or unblock a ticket.")
        if intent == "fyi" and TRANSITION_OVERRIDE_FIELDS & data.keys():
            raise RequestError("Only a Question takes an Ask override.")
        if intent == "fyi" and "review_at" in data:
            raise RequestError("FYIs do not take a requester review.")
        if intent == "fyi" and schedule:
            raise RequestError("FYIs do not take effort or a due date.")
        with tasks_storage.write(db()) as connection:
            task = ledger.find_task(connection, number)
            if task is None:
                raise NotFound()
            project = projects.row_project(task)
            require_visible_project(connection, project)
            require_editable_archive_state(connection, number)
            require_ring_member(connection, project, recipient)
            if unblocks is not None:
                require_same_ring(connection, project, require_visible_task(connection, unblocks))
            for _, url in evidence:
                if related := internal_link_project(connection, url):
                    require_visible_project(connection, related)
                    require_same_ring(connection, project, related)
            if ledger.is_knowledge(task):
                raise RequestError("Raise attention from a linked work ticket.", 409)
            if task["dri"] != sender:
                raise RequestError("Only the task owner can raise an attention request.", 403)
            if oidc_attention and not oidc_members.admitted_account(connection, issuer, recipient):
                raise RequestError("Choose a human who has signed in to this board.", 404)
            hint = request_evidence_hint(connection, evidence, recipient) if check_evidence else {}
            receipt = f"{projects.row_reference(task)} · Attention requested"
            if request_key is not None:
                original_tags = "COALESCE(original.tags, requests.tags)" if tasks_fyi.has_tags(connection) else "'[]'"
                previous = connection.execute(
                    f"""SELECT requests.id, requests.recipient,
                              COALESCE(original.reason, requests.reason) AS reason,
                              COALESCE(original.links, requests.links) AS links,
                              {original_tags} AS tags, original.revision AS original_revision,
                              requests.raised_at, requests.unblocks_task_id, requests.intent, requests.question
                       FROM attention_requests AS requests
                       LEFT JOIN attention_fyi_revisions AS original
                           ON original.request_id = requests.id AND original.revision = 0
                       WHERE requests.task_id = ? AND requests.sender = ? AND requests.request_key = ?""",
                    (number, sender, request_key),
                ).fetchone()
                if previous is not None:
                    saved_question = json.loads(previous["question"]) if previous["question"] is not None else {}
                    saved_options = saved_question.get("choices", [])
                    saved_intent = previous["intent"]
                    saved_priority = saved_question.get(ledger.ASK_PRIORITY_FIELD)
                    if saved_intent == "fyi":
                        saved_priority = tasks_fyi.priority(connection, previous["id"], previous["original_revision"])
                        priority = priority or "normal"
                    intent_changed = saved_intent is not None and (
                        intent is not None and saved_intent != intent or options and saved_intent != "ask"
                    )
                    if ((previous["recipient"], previous["reason"], previous["links"], previous["unblocks_task_id"]) != (
                        recipient, reason, links, unblocks,
                    ) or intent_changed or tasks_fyi.saved_tags(previous) != tags or saved_options != options
                            or saved_question.get("review_at") != data.get("review_at")
                            or saved_question.get("ask_schedule", {}) != schedule
                            or saved_priority != priority
                            or not question_selection_matches(saved_question, selection_mode)):
                        raise RequestError("This request key was already used for a different attention request.", 409)
                    result = {"id": previous["id"], "task_id": number, "raised_at": previous["raised_at"], "receipt": receipt, **hint}
                    if saved_intent != "fyi":
                        result["ask_policy"] = ask_write_policy(connection, task, sender, recipient, ledger.timestamp())
                        result.update(ask_receipt(connection, sender, recipient, "request", previous["id"],
                                                  retry=True, scheduled=bool(schedule)))
                    return result
            require_ticket_editable(task)
            confirm_ask_text(connection, project, data, "reason")
            if intent == "fyi" and connection.execute(
                """SELECT 1 FROM attention_requests WHERE task_id = ? AND intent = 'fyi'
                   AND handled_at IS NULL AND canceled_at IS NULL LIMIT 1""",
                (number,),
            ).fetchone():
                raise RequestError("This ticket already has a pending FYI. Check Sent requests to edit an FYI you sent.", 409)
            capacity.require_enabled(connection, project, priority)
            if intent != "fyi":
                require_question_choices(options)
                intent = "ask"
            if unblocks is not None and connection.execute(
                "SELECT 1 FROM tasks WHERE id = ?", (unblocks,),
            ).fetchone() is None:
                raise RequestError("Choose an existing ticket for this request to unblock.", 404)
            raised_at = ledger.timestamp()
            question = {"choices": options}
            if "review_at" in data:
                question["review_at"] = data["review_at"]
            if intent == "ask":
                if override_reason := check_pending_ask(connection, task, recipient, data):
                    question[ask_policy.OVERRIDE_REASON] = override_reason
                if schedule:
                    question["ask_schedule"] = schedule
                question[ask_policy.PROJECT_FIELD] = project
                if priority is not None:
                    question[ledger.ASK_PRIORITY_FIELD] = priority
            if options and (selection_mode or default_question_selection_mode(actor)) == "multiple":
                question["selection_mode"] = "multiple"
            identifier = tasks_storage.insert_id(
                connection, "INSERT INTO attention_requests "
                "(task_id, sender, recipient, reason, links, raised_at, unblocks_task_id, request_key, intent, question) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (number, sender, recipient, reason, links, raised_at, unblocks, request_key, intent,
                 json.dumps(question) if options else None),
            )
            if intent == "ask":
                request_reviews.schedule(connection, project, "attention", identifier, raised_at, data)
            if tags:
                save_request_tags(connection, identifier, tags)
            if intent == "fyi" and priority and priority != "normal":
                tasks_fyi.save_priority(connection, identifier, priority)
            ledger.bump_revision(connection, project)
            result = {"id": identifier, "task_id": number, "raised_at": raised_at, "receipt": receipt, **hint}
            if intent == "ask":
                request_trace.append(connection, app.config.get("REQUEST_TRACE", {}), project, identifier,
                                     "sent", sender, raised_at, links=evidence)
                result["ask_policy"] = ask_write_policy(connection, task, sender, recipient, raised_at)
                result.update(ask_receipt(connection, sender, recipient, "request", identifier,
                                          scheduled=bool(schedule)))
        if push_delivery and not ring1.private(db(), project):
            push_delivery.submit("attention", number, identifier)
        return result

    @app.get("/api/v1/tasks/<number>/decision/<int:request_id>")
    def decision_receipt(number, request_id):
        actor = current_actor(None if portal_reader else "human", sync_profile=False)
        recipient = actor["ledger_key"] if actor is not None and actor["kind"] == "human" else None
        if not 0 < request_id <= projects.MAX_ID:
            raise NotFound()
        compatible = (request.method == "GET" and compatible_answer_reads()
                      and (portal_reader or actor_key() == recipient))
        own_session = recipient is not None and answer_responder_key() == recipient
        editable = compatible and own_session and answer_editing_enabled()
        history = None
        if compatible and request.args.get("history") == "true":
            raw_before = request.args.get("before_generation")
            history = {
                "before": integer(raw_before, "before_generation") if raw_before is not None else None,
                "limit": integer(request.args.get("limit", 20), "limit", maximum=100),
            }
        def read_receipt(connection, projection):
            task_id = task_number(number)
            project = require_visible_task(connection, task_id)
            readings = query(connection)
            if recipient is not None:
                result = readings.decision_receipt(
                    task_id, request_id, recipient, answer_projection=projection,
                    editable_answers=editable, answer_history=history,
                )
                if result is not None:
                    return result, True
            if (portal_reader and not g.get("personal_agent_api")
                    and project is not None and not ring1.private(connection, project)):
                return readings.decision_receipt(task_id, request_id, None, answer_projection=projection), False
            return None, False

        with tasks_storage.read(db()) as connection:
            projection = decision_edits.AnswerProjection(connection) if compatible else None
            result, recipient_view = read_receipt(connection, projection)
        if projection is not None and projection.generations:
            with tasks_storage.write(db()) as connection:
                projection = decision_edits.AnswerProjection(connection)
                result, recipient_view = read_receipt(connection, projection)
                response = result.get("answer") if result is not None else None
                own_answer = response is None or response.get("resolved_by", recipient) == recipient
                if not (own_session and recipient_view and own_answer):
                    decision_edits.freeze_answers(connection, projection.generations,
                                                  reason="disclosure", at=ledger.timestamp())
        if result is None:
            raise NotFound()
        return result

    def decision_fields(data):
        other = data.get("other", False)
        if type(other) is not bool:
            raise RequestError("Use true or false for Other.")
        details = data.get("details", "")
        if not isinstance(details, str):
            raise RequestError("Provide details as text.")
        choice = text(data, "choice", optional=True)
        selection = None
        if "selected_choices" in data:
            selection = data["selected_choices"]
            if isinstance(selection, str) and request.endpoint.startswith("raft_action_"):
                selection = array_arg(data, "selected_choices", maximum=10)
            if not isinstance(selection, list) or not 1 <= len(selection) <= 10:
                raise RequestError("Select one to ten saved choices.")
        note = data.get("note", "")
        if choice is not None and not other and isinstance(note, str) and not note.strip():
            note = choice
        if selection is not None and not isinstance(note, str):
            raise RequestError("Enter an explanation as text.")
        return {"choice": choice, "selected_choices": selection, "other": other, "note": note,
                "details": details.strip() if "details" in data else None}

    def decision_note(fields):
        if fields["selected_choices"] is not None and not fields["note"].strip():
            return ""
        return text(fields, "note", maximum=None)

    @app.patch("/api/v1/tasks/<number>/decision/<int:request_id>")
    def edit_decision_receipt(number, request_id):
        if not answer_editing_enabled() or not 0 < request_id <= projects.MAX_ID:
            raise NotFound()
        actor = current_actor("human", write=True, required=True, sync_profile=False)
        if answer_responder_key() != actor["ledger_key"]:
            raise NotFound()
        data = json_body({"answer_event_id", "generation", "note", "choice", "details", "other", "selected_choices"})
        answer_id = integer(data.get("answer_event_id"), "answer_event_id")
        generation = integer(data.get("generation"), "generation")
        fields = decision_fields(data)
        fields["note"] = decision_note(fields)
        with tasks_storage.write(db()) as connection:
            task_id = task_number(number)
            require_visible_task(connection, task_id)
            try:
                decision_edits.edit_answer_in_transaction(
                    connection, task_id=task_id, request_id=request_id, answer_id=answer_id,
                    generation=generation, actor=actor["ledger_key"], at=ledger.timestamp(), **fields,
                )
            except LookupError:
                raise NotFound() from None
            except ValueError as error:
                raise RequestError(str(error), 409) from None
            return query(connection).decision_receipt(
                task_id, request_id, actor["ledger_key"], answer_projection=decision_edits.AnswerProjection(connection),
                editable_answers=True,
            )

    def is_agent_question(task_id, request_id, *, recipient=None):
        sender = db().execute(
            """SELECT principal.kind, ask.waiting_on FROM events AS ask
               JOIN board_principals AS principal ON principal.ledger_key = ask.actor
               WHERE ask.id = ? AND ask.task_id = ?""",
            (request_id, task_id),
        ).fetchone()
        return (sender is not None and sender["kind"] == "agent"
                and (recipient is None or sender["waiting_on"] == recipient))

    @app.post("/api/v1/tasks/<number>/decision")
    def decision(number):
        actor = current_actor("human", write=True)
        data = json_body({"request_id", "note", "choice", "details", "other", "selected_choices"})
        fields = decision_fields(data)
        task_id = task_number(number)
        request_id = integer(data.get("request_id"), "request_id")
        fields["note"] = decision_note(fields)
        result = mutate(
            "decide", actor, data, id=task_id, request_id=request_id, **fields,
            track_decision_answer=(decision_answer_edits and compatible_answer_reads()
                                   and answer_responder_key() == actor["ledger_key"]),
        )
        if is_agent_question(task_id, request_id):
            result["agent_question"] = True
        return result

    def resolve_ticket_question(actor, task_id, data):
        if not can_resolve_ticket_request(actor):
            raise RequestError("Use a signed project member to resolve a ticket Question.", 403)
        other = data.get("other")
        if request.endpoint == "raft_action_resolve-ticket-question" and other in ("true", "false"):
            data = {**data, "other": other == "true"}
        fields = decision_fields(data)
        fields["note"] = decision_note(fields)
        request_id = integer(data.get("request_id"), "request_id")
        result = mutate(
            "decide", actor, data, id=task_id, request_id=request_id, **fields, ticket_question=True,
            track_decision_answer=(decision_answer_edits and compatible_answer_reads() and actor["kind"] == "human"),
        )
        if is_agent_question(task_id, request_id, recipient=actor["ledger_key"]):
            result["agent_question"] = True
        return result

    @app.post("/api/v1/tasks/<number>/decision/resolve")
    def answer_ticket_question(number):
        actor = current_actor(write=True, required=True)
        return resolve_ticket_question(actor, task_number(number),
                                       json_body({"request_id", "note", "choice", "details", "other", "selected_choices"}))

    @app.patch("/api/v1/profile")
    def edit_profile_text():
        actor = current_actor(write=True)
        data = json_body({"role", "short_role", "description"})
        return edit_profile(actor, role=data.get("role"), short_role=data.get("short_role"),
                            description=data.get("description"))

    @app.patch("/api/v1/profile/goal")
    def save_profile_goal():
        actor = current_actor(write=True)
        project = project_filter(request.args, use_default=True)
        data = json_body({"goal", "work_setup"})
        if "goal" not in data:
            raise RequestError("Provide a goal or null to clear it.")
        saved, feedback = save_dated_goal(project, actor["ledger_key"], data["goal"],
                                          initial_advance=profile_initial_advance(data))
        return {"goal": saved, **feedback}

    @app.patch("/api/v1/profile/milestone")
    def save_profile_milestone():
        actor = current_actor(write=True)
        project = project_filter(request.args, use_default=True)
        data = json_body({"goal", "previous", "work_setup"})
        if "goal" not in data:
            raise RequestError("Provide a milestone or null to clear it.")
        previous = text(data, "previous", optional=True, maximum=200)
        saved, feedback = save_dated_goal(project, actor["ledger_key"], data["goal"], named=True, previous=previous,
                                          initial_advance=profile_initial_advance(data))
        return {"milestone": saved, **feedback}

    def profile_initial_advance(data):
        if "work_setup" not in data:
            return None
        setup = data["work_setup"]
        if setup in ({}, {"advance_mode": None}):
            return "review_only"
        if setup == {"advance_mode": "with_review"}:
            return "with_review"
        raise RequestError("Choose with_review or null for a new Goal's advance_mode.")

    def dated_exploration(data):
        mode = data.get("keep_exploring")
        if mode in ("true", "false"):
            mode = mode == "true"
        if "keep_exploring" in data and type(mode) is not bool:
            raise RequestError("Send keep_exploring as true or false.")
        criterion = text(data, "stopping_criterion", maximum=goals.CRITERION_LIMIT, optional=True)
        if mode and (not criterion or not criterion.isprintable()):
            raise RequestError("Provide a one-line stopping criterion.")
        if not mode and "stopping_criterion" in data:
            raise RequestError("Send a stopping criterion only for Keep exploring.")
        return mode, criterion

    def set_dated_exploration(connection, number, criterion):
        return tasks_guidance.set_project_value(connection, goals.EXPLORATION_SETTING + str(number), criterion)

    def save_dated_goal(project, owner, value, *, named=False, previous=None, allow_exact_retry=False,
                        include_ticket=False, initial_advance=None):
        feedback = {}
        if named and value is None and previous is None:
            raise RequestError("Choose the milestone to clear by name.")
        try:
            with tasks_storage.write(db()) as connection:
                require_visible_project(connection, project)
                require_active_project(connection, project)
                goal = None
                mode, criterion = None, None
                if value is not None:
                    if not isinstance(value, dict) or value.keys() - {
                        "summary", "deadline", "tickets", "keep_exploring", "stopping_criterion",
                    }:
                        raise ValueError("Provide a summary, deadline, optional ticket IDs and exploration mode.")
                    mode, criterion = dated_exploration(value)
                    summary = text(value, "summary", maximum=200)
                    if not summary.isprintable():
                        raise ValueError("Provide a one-line goal summary.")
                    deadline = value.get("deadline")
                    if not isinstance(deadline, str) or date.fromisoformat(deadline).isoformat() != deadline:
                        raise ValueError("Provide the goal deadline in YYYY-MM-DD format.")
                    references = value.get("tickets", [])
                    if not isinstance(references, list) or len(references) > 50:
                        raise ValueError("Link up to 50 ticket IDs.")
                    ids = list(dict.fromkeys(task_number(ref) for ref in references))
                    goal = summary, deadline, ids
                if named:
                    saved, created = goals.save_milestone(
                        connection, project, owner, previous, goal, allow_exact_retry=allow_exact_retry,
                    )
                else:
                    saved, created = goals.save(connection, project, owner, goal)
                if saved is not None:
                    kind = "milestone" if named else "original"
                    row = next(row for row in goals.goal_rows(connection, [owner], project, kind)
                               if not named or row["summary"] == saved["summary"])
                    if include_ticket:
                        saved["ticket"] = projects.row_reference(row)
                    if mode is not None:
                        set_dated_exploration(connection, row["id"], criterion)
                    else:
                        criterion = row["stopping_criterion"]
                    if criterion:
                        saved.update(keep_exploring=True, stopping_criterion=criterion)
                if created is not None:
                    goal_outcomes.materialize_created_goal(connection, project, created)
                    if initial_advance and not mode:
                        goal_work_setup.initialize_work_setup(
                            connection, goal_outcomes.bound_to_ticket(connection, created), initial_advance,
                        )
                if saved is not None and initial_advance is not None:
                    bound = goal_outcomes.bound_to_ticket(connection, row["id"])
                    feedback = review_only_feedback(connection, bound, owner, goal_outcomes.outcome_timestamp())
                ledger.bump_revision(connection, project)
        except (ValueError, LookupError) as error:
            raise RequestError(str(error)) from error
        return saved, feedback

    def save_standing_goal(project, owner, value, fields, *, include_ticket=False, initial_advance=None):
        summary = None if value is None else text({"summary": value}, "summary", maximum=goals.STANDING_LIMIT)
        if summary is not None and not summary.isprintable():
            raise RequestError("Provide a one-line goal summary.")
        create = fields.get("create", False)
        if create in ("true", "false"):
            create = create == "true"
        if type(create) is not bool:
            raise RequestError("Send create as true or false.")
        ticket = text(fields, "ticket", optional=True, maximum=28)
        if create and (ticket is not None or summary is None):
            raise RequestError("Explicit creation requires a summary and no existing Goal ticket.")
        mode = fields.get("keep_exploring")
        if "keep_exploring" in fields and type(mode) is not bool:
            raise RequestError("Send keep_exploring as true or false.")
        if mode is True and summary is None:
            raise RequestError("Enable Keep exploring on an active standing goal.")
        if "stopping_criterion" in fields and (mode is not True or summary is None):
            raise RequestError("Enable Keep exploring on an active standing goal to save its criterion.")
        criterion = fields.get("stopping_criterion", "")
        if not isinstance(criterion, str) or len(criterion) > goals.CRITERION_LIMIT or (criterion and not criterion.isprintable()):
            raise RequestError("Provide a one-line stopping criterion of up to 500 characters.")
        criterion = criterion.strip()
        with tasks_storage.write(db()) as connection:
            require_visible_project(connection, project)
            require_active_project(connection, project)
            ticket_id = task_number(ticket) if ticket is not None else None
            try:
                saved, created, changed = goals.save_standing(
                    connection, project, owner, summary, create=create, ticket_id=ticket_id,
                    keep_exploring=mode, criterion=criterion,
                )
                if created is not None:
                    goal_outcomes.materialize_created_goal(connection, project, created)
                    if initial_advance and not mode:
                        goal_work_setup.initialize_work_setup(
                            connection, goal_outcomes.bound_to_ticket(connection, created), initial_advance,
                        )
            except ValueError as error:
                raise RequestError(str(error)) from error
            except LookupError as error:
                raise RequestError(str(error), 404) from error
            if changed:
                ledger.bump_revision(connection, project)
            feedback = {}
            if saved is not None:
                reference = saved["ticket"]
                if initial_advance is not None:
                    selected = created if created is not None else (ticket_id or task_number(reference))
                    bound = goal_outcomes.bound_to_ticket(connection, selected)
                    feedback = review_only_feedback(connection, bound, owner, goal_outcomes.outcome_timestamp())
                if not (include_ticket or create or ticket is not None):
                    saved.pop("ticket")
            return saved, feedback

    @app.patch("/api/v1/profile/standing-goal")
    def edit_standing_goal():
        actor = current_actor(write=True)
        project = project_filter(request.args, use_default=True)
        data = json_body({"summary", "create", "ticket", "keep_exploring", "stopping_criterion", "work_setup"})
        if "summary" not in data:
            raise RequestError("Provide a goal summary or null to clear it.")
        saved, feedback = save_standing_goal(project, actor["ledger_key"], data["summary"], data,
                                             initial_advance=profile_initial_advance(data))
        return {"standing_goal": saved, **feedback}

    @app.post("/api/v1/profile/avatar")
    def edit_avatar():
        actor = current_actor(write=True)
        avatar = request.files.get("avatar")
        if avatar is None:
            raise RequestError("Choose an image to upload.")
        return edit_profile(
            actor, role=request.form.get("role"), short_role=request.form.get("short_role"),
            description=request.form.get("description"),
            avatar=avatar.stream.read(profiles.MAX_AVATAR_BYTES + 1),
        )

    def has_cacheable_profile(owner):
        principal = actor_key()
        if principal is None or request.headers.get("Authorization"):
            return False
        connection = db()
        public, public_args = ring1.visibility(connection, "tasks.project_prefix", None)
        visible, visible_args = ring1.visibility(connection, "tasks.project_prefix", principal)
        # Restrict freshness to profiles already exposed by ordinary board work.
        return connection.execute(
            f"""SELECT 1 FROM tasks WHERE dri = ? AND {ledger.work_records_sql(connection)}
                AND {public} AND {visible} LIMIT 1""", (owner, *public_args, *visible_args),
        ).fetchone() is not None

    def profile_image(contents, digest, *, owner=None):
        mimetype = profiles.imported_avatar_mimetype(contents)
        response = send_file(BytesIO(contents), mimetype=mimetype, etag=digest)
        if owner is not None and has_cacheable_profile(owner):
            response.headers["Cache-Control"] = "private, max-age=300"
            response.vary.update(("Cookie", "Authorization"))
        if mimetype == "image/svg+xml":
            response.headers["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
        return response

    @app.get("/api/v1/avatars/<subject>/previous")
    def previous_avatar(subject):
        current_actor()
        if raft is None:
            raise NotFound()
        with tasks_storage.changes(db()) as connection:
            image = profiles.legacy_avatar(connection, subject, raft.profile_photo_url, raft.profile_photo)
        if image is None or image["provider_avatar_digest"] is None:
            raise NotFound()
        return profile_image(image["provider_avatar"], image["provider_avatar_digest"])

    @app.get("/api/v1/avatars/<subject>/<digest>")
    def avatar(subject, digest):
        current_actor()
        row = db().execute(
            """
            SELECT ledger_key, CASE WHEN avatar_digest = :digest THEN avatar ELSE provider_avatar END AS contents
            FROM board_principals WHERE subject = :subject
                AND (avatar_digest = :digest OR provider_avatar_digest = :digest)
            """, {"subject": subject, "digest": digest},
        ).fetchone()
        if row is None:
            raise RequestError("Avatar not found.", 404)
        return profile_image(row["contents"], digest, owner=row["ledger_key"])

    def assignee_goal_rows(connection, board, info, owner, project, principal, projection):
        prefixes = {project} if project is not None else set(info["projects"])
        legacy = [row for row in goals.goal_rows(connection, [owner], project) if row["project_prefix"] in prefixes]
        legacy_ids = {row["id"] for row in legacy}
        records = [row for row in goal_outcomes.listing(connection, project, principal, owner=owner)
                   if row["legacy_task_id"] in legacy_ids or (row["legacy_task_id"] is None and row["state"] == "open")]
        fields = ("goal_id", "project", "ticket", "legacy_ticket", "title", "owner", "owner_profile", "state",
                  "deadline", "deadline_missed", "linked_work", "created_at", "last_activity_at", "health_status",
                  "assessment", "latest_review")
        items = []
        for goal in present_goal_list(connection, records, project, principal, projection, owner=owner):
            item = {field: goal[field] for field in fields}
            item["idle_advance"] = {"enabled": goal["idle_advance"]["enabled"]}
            if principal is None and not portal_reader and item["assessment"] is not None:
                item["assessment"] = {"status": item["assessment"]["status"]}
            items.append(item)
        mapped = {record["legacy_task_id"]: item for record, item in zip(records, items)
                  if record["legacy_task_id"] is not None}
        originals = {}
        for row in legacy:
            if row["id"] not in mapped:
                originals.setdefault(row["project_prefix"], []).append(row["id"])
        fallback = {item["id"]: item for prefix, ids in originals.items()
                    for item in board.goal_activity(prefix, goal_ids=ids, include_public_evidence=portal_reader)["items"]}
        rows = {}
        modes = {"standing": "standing-goal", "original": "goal", "milestone": "milestone"}
        for row in legacy:
            prefix = row["project_prefix"]
            item = mapped.get(row["id"])
            if item is None:
                original = fallback[row["id"]]
                item = {field: original[field] for field in (
                    "key", "project", "summary", "owner", "profile", "state", "deadline", "idle_advance",
                    "created_at", "last_completed_at", "health_status", "assessment", "latest_review",
                ) if field in original}
                item.update(title=original["summary"], ticket=original["key"], linked_work=[
                    {"ticket": task["key"], "title": task["title"], "owner": owner}
                    for task in goals.tickets(connection, prefix, owner, json.loads(row["ticket_ids"]))
                ])
            item.update(kind=row["kind"], profile_mode=modes[row["kind"]])
            if item["title"] != row["summary"]:
                item["profile_summary"] = row["summary"]
            rows.setdefault(prefix, []).append(item)
        for record, item in zip(records, items):
            if record["legacy_task_id"] is None:
                rows.setdefault(item["project"], []).append(item)
        return rows

    @app.get("/api/v1/assignee")
    def assignee():
        args = request.args
        actor = current_actor()
        owner = text(args, "owner", maximum=160)
        project = project_scope(args)
        principal = actor_key()

        def render(projection):
            with tasks_storage.read(db()) as connection:
                board = query(connection)
                info = board.assignee(owner, project=project, include_projects=True)
                if info is None:
                    raise RequestError("Assignee not found.", 404)
                info["postboard_available"] = bool(
                    project and (info.get("profile") or {}).get("kind") == "agent"
                    and tasks_storage.has_table(connection, "dri_postboards")
                    and project in info["projects"] and ring1.visible(connection, project, owner)
                    and not owner.startswith("watcher:") and profiles.get(connection, owner) is not None
                )
                if project is None:
                    # Goal-only and historical projects need not have a readable postboard.
                    info["postboard_projects"] = []
                    if (info["projects"] and (info.get("profile") or {}).get("kind") == "agent"
                            and not owner.startswith("watcher:") and profiles.get(connection, owner)
                            and tasks_storage.has_table(connection, "dri_postboards")):
                        visible, bindings = ring1.visibility(connection, "projects.prefix", owner)
                        marks = ", ".join("?" for _ in info["projects"])
                        info["postboard_projects"] = [row["prefix"] for row in connection.execute(
                            f"""SELECT prefix FROM projects WHERE prefix IN ({marks}) AND {visible}
                                AND {projects.active_sql("projects.prefix")} ORDER BY title, prefix""",
                            (*info["projects"], *bindings),
                        )]
                watch_projects = info["projects"] if project is None else (project,)
                if actor and any(board.watchable_assignee(owner, prefix) for prefix in watch_projects):
                    info["watching"] = watches.watches_assignee(connection, actor["ledger_key"], owner)
                rows = assignee_goal_rows(connection, board, info, owner, project, principal, projection)
                info["goal_rows"] = rows.get(project, [])
                if extra_goal_projects := rows.keys() - set(info["projects"]):
                    prefixes = (*info["projects"], *extra_goal_projects)
                    marks = ", ".join("?" for _ in prefixes)
                    info["projects"] = [row["prefix"] for row in connection.execute(
                        f"SELECT prefix FROM projects WHERE prefix IN ({marks}) ORDER BY title, prefix", prefixes,
                    )]
                if project is None:
                    bundles = {entry["project"]: entry for entry in info["project_goals"]}
                    info["project_goals"] = [
                        {**bundles.get(prefix, {"project": prefix, "goal": None, "standing_goal": None,
                                                "standing_goals": [], "milestones": []}),
                         "goal_rows": rows.get(prefix, [])}
                        for prefix in info["projects"] if prefix in bundles or prefix in rows
                    ]
                return info

        return compatible_answer_read(render) if principal is not None or portal_reader else render(None)

    def postboard_ticket_ids(connection, project, references):
        if not isinstance(references, list) or len(references) > 50:
            raise RequestError("Provide up to 50 source ticket IDs.")
        numbers = []
        for reference in references:
            if type(reference) is int:
                number = integer(reference, "Source ticket ID")
            elif isinstance(reference, str):
                number = task_number(reference)
            else:
                raise RequestError("Use a ticket key or numeric ID for each source.")
            if project_for_task(connection, number) != project:
                raise RequestError("Choose source tickets from this project.", 404)
            numbers.append(number)
        return list(dict.fromkeys(numbers))

    def dri_postboard(actor, project, dri, operation, data):
        key = actor_key()
        project = project_filter({"project": project})
        if (local := g.get("local_dri")) is not None and local["project"] != project:
            raise NotFound()
        writing = operation == "append"
        with (tasks_storage.write(db()) if writing else tasks_storage.read(db())) as connection:
            require_visible_project(connection, project)
            if not tasks_storage.has_table(connection, "dri_postboards"):
                raise NotFound()
            owner = require_person(dri, kind="agent")
            require_ring_member(connection, project, owner)
            if project not in query().assignee_projects(owner):
                raise NotFound()
            can_edit = actor is not None and actor["kind"] == "agent" and key == owner
            if operation == "history":
                paging = page_args(data)
                rows = postboards.revisions(connection, project, owner, before=paging["before"], limit=paging["limit"] + 1)
                items = [postboards.public_revision(connection, row, project, base) for row in rows[:paging["limit"]]]
                return {"items": items, "next_cursor": items[-1]["revision_id"] if len(rows) > len(items) else None}

            rows = postboards.revisions(connection, project, owner)
            current = rows[0] if rows else None
            if operation == "append":
                if not can_edit:
                    raise RequestError("Only the signed DRI can update their own postboard.", 403)
                if "expected_revision_id" not in data:
                    raise RequestError("Provide the current revision ID, or null for the first save.")
                expected = data["expected_revision_id"]
                if expected is not None:
                    expected = integer(expected, "Expected revision ID")
                latest = current["revision_id"] if current else None
                if expected != latest:
                    raise RequestError("The postboard changed. Reload before saving your draft.", 409)
                content = text(data, "content", maximum=8000, strip=False)
                sources = postboard_ticket_ids(connection, project, data.get("source_ticket_ids"))
                number = 1 if latest is None else latest + 1
                postboards.append(connection, project, owner, number, content, sources, ledger.timestamp())
                ledger.bump_revision(connection, project)
                current = postboards.revisions(connection, project, owner)[0]
            return {
                "project": project, "dri": owner, "can_edit": can_edit,
                "current": postboards.public_revision(connection, current, project, base) if current else None,
            }

    @app.get("/api/v1/projects/<project>/postboards/<dri>")
    def postboard_read(project, dri):
        return dri_postboard(current_actor(), project, dri, "read", request.args)

    @app.get("/api/v1/projects/<project>/postboards/<dri>/revisions")
    def postboard_history(project, dri):
        return dri_postboard(current_actor(), project, dri, "history", request.args)

    @app.post("/api/v1/projects/<project>/postboards/<dri>/revisions")
    def postboard_append(project, dri):
        actor = current_actor(write=True, required=True)
        return dri_postboard(actor, project, dri, "append",
                             json_body({"content", "source_ticket_ids", "expected_revision_id"}))

    @app.get("/api/v1/assignee/reviews")
    def assignee_reviews():
        current_actor()
        args = request.args
        owner = text(args, "owner", maximum=160)
        before = ordered_feed_cursor(args, ("peer", "review"), "the agent's reviews")
        limit = integer(args.get("limit", 20), "limit", maximum=100)
        with tasks_storage.read(db()):
            reviews = query().request_log(
                project=project_scope(args), actionable_reviewer=owner, before=before, limit=limit,
            )
        fields = ("id", "phase", "request_key", "request_title", "source_id", "source_key", "source_title")
        return {**reviews, "items": [{field: row[field] for field in fields} for row in reviews["items"]]}

    @app.post("/api/v1/assignee/watch")
    def assignee_watch():
        actor = current_actor(write=True, required=True)
        args = request.args
        owner = text(args, "owner", maximum=160)
        project = project_scope(args)
        selected = json_body({"watch"}).get("watch")
        if type(selected) is not bool:
            raise RequestError("Choose whether to watch this person or DRI.")
        board = query()
        watch_projects = board.assignee_projects(owner) if project is None else (project,)
        if not any(board.watchable_assignee(owner, prefix) for prefix in watch_projects):
            raise RequestError("Assignee not found.", 404)
        viewer = actor["ledger_key"]
        with tasks_storage.write(db()) as connection:
            if watches.set_assignee_watch(connection, viewer, owner, selected):
                ledger.bump_revision(connection)
                audit.record(connection, scope="private", actor=viewer, operation="watch" if selected else "unwatch",
                             record_type="assignee_watch", record_id=owner, at=ledger.timestamp())
        return {"watching": selected}

    @app.get("/api/v1/assignee-avatar/<subject>/<digest>")
    def assignee_avatar(subject, digest):
        current_actor()
        row = db().execute(
            "SELECT ledger_key, avatar FROM board_assignee_imports WHERE subject = ? AND avatar_digest = ?",
            (subject, digest),
        ).fetchone()
        if row is None:
            raise NotFound()
        return profile_image(row["avatar"], digest, owner=row["ledger_key"])

    def assignee_scope(connection, project, *, attention=False):
        # Built-in watchers keep attribution but cannot pick up assigned work.
        scope = " AND board_principals.ledger_key NOT LIKE 'watcher:%'"
        subjects = []
        if project == projects.DEFAULT and project_roster is not None:
            subjects = list(projects.writer_roster(connection, project_roster))
            members = ", ".join("?" for _ in subjects)
            eligible = f"subject IN ({members})" if subjects else "FALSE"
            if project == team_dri_project:
                eligible += """ OR EXISTS (SELECT 1 FROM external_agent_enrollments AS enrollment
                                          WHERE enrollment.principal = board_principals.ledger_key
                                          AND board_principals.ledger_key LIKE 'external-agent:%'
                                          AND enrollment.project = ? AND enrollment.actions = ?)"""
                subjects.extend((project, external_agents.TEAM_ACTIONS_VALUE))
            scope += f" AND (kind <> 'agent' OR {eligible})"
        if member_mode == "oidc" and attention:
            scope += f" AND ledger_key IN ({oidc_members.ADMITTED_ACCOUNTS_SQL})"
            subjects.append(issuer)
        if external_agent_auth:
            scope += """ AND (board_principals.ledger_key NOT LIKE 'external-agent:%' OR EXISTS (
                         SELECT 1 FROM external_agent_enrollments AS enrollment
                         WHERE enrollment.principal = board_principals.ledger_key AND enrollment.project = ?
                         AND ((enrollment.actions = ? AND ?) OR (enrollment.actions <> ? AND ?))))"""
            subjects.extend((project, external_agents.TEAM_ACTIONS_VALUE, project == team_dri_project,
                             external_agents.TEAM_ACTIONS_VALUE, external_agent_pilot))
        else:
            scope += " AND board_principals.ledger_key NOT LIKE 'external-agent:%'"
        if ring1.private(connection, project):
            scope += """ AND EXISTS (SELECT 1 FROM project_ring1_members AS membership
                       WHERE membership.project = ? AND membership.principal = board_principals.ledger_key)"""
            subjects.append(project)
        if tasks_storage.has_table(connection, "project_dri_removals"):
            scope += """ AND NOT EXISTS (SELECT 1 FROM project_dri_removals AS removal
                       WHERE removal.project = ? AND removal.principal = board_principals.ledger_key)"""
            subjects.append(project)
        return scope, subjects

    def reporting_directory(connection, project):
        scope, bindings = assignee_scope(connection, project)
        if tasks_storage.has_table(connection, "local_dris"):
            scope += """ AND NOT EXISTS (SELECT 1 FROM local_dris AS local
                       WHERE local.actor = board_principals.ledger_key AND local.project <> ?)"""
            bindings.append(project)
        rows = connection.execute(
            f"""SELECT {profiles.FIELDS} FROM board_principals
                WHERE kind IN ('human', 'agent'){scope} ORDER BY LOWER(name), ledger_key""", bindings,
        )
        return {row["ledger_key"]: profiles.public_profile(row, base) for row in rows}

    def reporting_state(connection):
        try:
            return reporting.read_state(connection)
        except ValueError as error:
            raise RequestError("An administrator must reconcile the Reports to settings.", 409) from error

    def reporting_items(project, directory, links):
        for key, profile in directory.items():
            kind = "human" if profile["kind"] == "human" else profile["dri_kind"] + "_dri"
            parent = links.get(key)
            yield {"project": project, "key": key, "profile": profile, "kind": kind,
                   "reports_to": parent if parent in directory else None}

    def reporting_projects(actor, selected):
        if selected:
            return [selected]
        return [p["prefix"] for p in project_directory(actor)["items"]]

    def dri_group(data, project, individual):
        if "dri_group" not in data:
            return None
        if individual is not None:
            raise RequestError("Choose a DRI group or an individual filter.")
        value = text(data, "dri_group", maximum=168)
        mode, _, parent = value.partition(":")
        if value != "team" and (mode != "reports" or not parent):
            raise RequestError("Choose team or reports:<parent key>.")
        result = {}
        links = reporting_state(db())[0] if value != "team" else {}
        for prefix in reporting_projects(g.get("actor"), project):
            require_visible_project(db(), prefix)
            directory = reporting_directory(db(), prefix)
            if value == "team":
                result[prefix] = [k for k, profile in directory.items() if profile.get("dri_kind") == "team"]
            elif parent in directory and directory[parent]["kind"] == "human":
                result[prefix] = [k for k in directory if k == parent or links.get(k) == parent]
        return result

    def reporting_editor(actor, *, shared=False):
        if shared and g.get("personal_agent_api") == "login_required":
            return project_admin.manager(actor, project_admin_subject)
        return actor_key() is not None and manages_project_admin_permissions(actor)

    @app.route("/api/v1/projects/<project>/agent-consent", methods=("GET", "PATCH"))
    def project_agent_consent(project):
        writing = request.method == "PATCH"
        current_actor("agent", write=writing, required=True)
        principal = actor_key()
        if not principal or g.get("personal_agent_api") or g.get("local_dri"):
            raise RequestError("Sign in as the agent answering for itself.", 403)
        fields = {"assignments", "project_defaults", "manager"}
        changes = json_body(fields) if writing else {}
        if writing and not changes:
            raise RequestError("Provide at least one answer.")
        for field in changes.keys() - {"manager"}:
            if not isinstance(changes[field], bool):
                raise RequestError(f"Send {field} as true or false.")
        with (tasks_storage.write if writing else tasks_storage.read)(db()) as connection:
            project = project_filter({"project": project})
            directory = reporting_directory(connection, project)
            if principal not in directory:
                raise NotFound()
            manager = reporting_state(connection)[0].get(principal)
            if manager not in directory or directory[manager]["kind"] != "human":
                manager = None
            if "manager" in changes and changes["manager"] is not False:
                if not manager or changes["manager"] != manager:
                    raise RequestError("Choose the current visible manager or send false.", 409)
            key = f"agent-consent:{project}:{principal}"
            row = connection.execute("SELECT value FROM board_settings WHERE key = ?", (key,)).fetchone()
            answers = json.loads(row[0]) if row else dict.fromkeys(fields)
            if writing:
                require_active_project(connection, project)
                if any(answers[field] != value for field, value in changes.items()):
                    answers.update(changes)
                    connection.execute(
                        """INSERT INTO board_settings (key, value) VALUES (?, ?)
                           ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
                        (key, json.dumps(answers, sort_keys=True)),
                    )
                    ledger.bump_revision(connection)
                    audit.record(connection, scope="private", actor=principal, operation="agent-consent",
                                 record_type="project", record_id=project, at=ledger.timestamp())
            # Never return an old approval as an answer for a different or hidden manager.
            if answers["manager"] and answers["manager"] != manager:
                answers["manager"] = None
            return {"project": project, "agent": principal, "current_manager": manager, "answers": answers}

    @app.get("/api/v1/reporting-lines")
    def reporting_lines():
        actor = current_actor(required=not portal_reader and not local_readonly)
        return read_reporting_lines(actor, request.args)

    def read_reporting_lines(actor, data, *, shared=False):
        items = []
        with tasks_storage.read(db()) as connection:
            selected = project_scope(data)
            links, pending = reporting_state(connection)
            for project in reporting_projects(actor, selected):
                require_visible_project(connection, project)
                directory = reporting_directory(connection, project)
                items.extend(reporting_items(project, directory, links))
        admin = reporting_editor(actor, shared=shared)
        result = {"items": items, "editable": admin and not pending}
        if selected is None and admin:
            if pending:
                result["upgrade_pending"] = True
            # Settings can edit two visible identities that never share a project.
            visible = {item["key"] for item in items}
            result["assignments"] = {agent: parent for agent, parent in links.items()
                                     if agent in visible and parent in visible}
        return result

    @app.put("/api/v1/reporting-lines")
    def change_reporting_line():
        actor = current_actor(write=True, required=True)
        return save_reporting_line(actor, json_body({"agent", "reports_to"}))

    def save_reporting_line(actor, data, *, shared=False):
        if not reporting_editor(actor, shared=shared):
            raise RequestError(
                "Only the configured human administrator can change reporting lines. "
                "Sign in as that person and open Settings → Reports to.", 403,
            )
        if "project" in data:
            raise RequestError("Reporting lines apply to all projects. Omit project to confirm a global edit.")
        agent = text(data, "agent", maximum=160)
        if "reports_to" not in data:
            raise RequestError("Choose a person, or send null to clear the reporting line.")
        parent = None if data["reports_to"] is None else text(data, "reports_to", maximum=160)
        with tasks_storage.write(db()) as connection:
            directory = {}
            for project in reporting_projects(actor, None):
                directory.update(reporting_directory(connection, project))
            if agent not in directory or directory[agent]["kind"] != "agent":
                raise RequestError("Choose a visible agent.", 404)
            if parent is not None and (parent not in directory or directory[parent]["kind"] != "human"):
                raise RequestError("Choose a visible person.", 404)
            links, pending = reporting_state(connection)
            if pending:
                raise RequestError("Reports to edits are paused during the upgrade.", 409)
            if links.get(agent) != parent:
                if parent is None:
                    del links[agent]
                else:
                    links[agent] = parent
                reporting.save(connection, links)
                audit.record(connection, scope="private", actor=actor_key(), operation="set-reporting-line",
                             record_type="agent", record_id=agent, at=ledger.timestamp())
            return {"agent": agent, "reports_to": parent}

    def assignees(data, *, requester=None):
        paging = page_args(data)
        term = text(data, "query", optional=True, maximum=100) or ""
        limit = paging["limit"]
        project = project_filter(data, use_default=True)
        connection = db()
        scope, subjects = assignee_scope(connection, project, attention=data.get("attention") == "true")
        sort = tasks_storage.principal_order(connection)
        username_match = tasks_storage.find_text(connection, "LOWER(username)", "LOWER(?)")
        name_match = tasks_storage.find_text(connection, "LOWER(name)", "LOWER(?)")
        rows = connection.execute(
            f"""
            SELECT {sort} AS rowid, {profiles.FIELDS} FROM board_principals
            WHERE {sort} < ? AND ({username_match} > 0 OR {name_match} > 0){scope}
            ORDER BY {sort} DESC LIMIT ?
            """, (paging["before"] or projects.MAX_ID, term, term, *subjects, limit + 1),
        ).fetchall()
        items = []
        for row in rows[:limit]:
            profile = profiles.public_profile(row, base)
            if requester is not None and row["kind"] == "agent":
                eligible = project_agent(row, project)
                ready = eligible and peer_asks.delivery_ready(connection, row["ledger_key"], project, requester["ledger_key"])
                profile.update(accepts_agent_asks=eligible, agent_ask_restriction=None,
                               agent_ask_delivery_ready=ready)
            items.append(profile)
        return {
            "items": items,
            "next_cursor": rows[limit - 1]["rowid"] if len(rows) > limit else None,
        }

    @app.get("/api/v1/assignees")
    def people():
        return assignees(request.args, requester=current_actor())

    def assignee_candidates(name, project, *, oidc_attention=False):
        filters = {"query": name.removeprefix("@"), "project": project}
        if oidc_attention:
            filters["attention"] = "true"
        while True:
            page = assignees(filters)
            yield from page["items"]
            if page["next_cursor"] is None:
                return
            filters["before"] = page["next_cursor"]

    def resolve_assignee(name, kind, project, *, oidc_attention=False):
        try:
            return exact_person_id(assignee_candidates(name, project, oidc_attention=oidc_attention), name, kind)
        except ValueError as error:
            raise RequestError(str(error)) from error

    def change_peer_ask(actor, data, number):
        change = text(data, "transition", maximum=20)
        manual = change in ("manual-create", "manual-result")
        if manual:
            change = change.removeprefix("manual-")
        if change not in peer_asks.TRANSITIONS:
            raise RequestError("Choose a supported peer-request action.")
        title = text(data, "title", optional=True, maximum=peer_asks.REQUEST_TITLE_LIMIT)
        if title is not None:
            if change != "create":
                raise RequestError("Provide a title only when creating a peer request.")
            if len(title.splitlines()) != 1:
                raise RequestError("Provide a one-line peer request title.")
        recipient = text(data, "recipient", optional=change != "create", maximum=160)
        if change == "create":
            recipient = require_person(recipient, "agent", task_id=number)
        elif recipient is not None:
            raise RequestError("Provide a recipient only when creating a peer request.")
        review = record_id(data["review"], "W-", "review ID") if data.get("review") is not None else None
        pin_fields = ("review_pr", "review_head", "review_base")
        revision = None
        if any(field in data for field in pin_fields):
            revision = tuple(text(data, field) for field in pin_fields)
        manual_review = revision if manual else None
        stamp_review = None if manual else revision
        if manual and manual_review is None:
            raise RequestError("Provide the manual pull request, head, and base when opening or returning its review.")
        if review is not None and change not in ("create", "correct-result"):
            raise RequestError("Link a review when creating a peer request or correcting a recorded result.")
        if review is not None and manual_review is not None:
            raise RequestError("Use either a worker review or a manual PR review.")
        if stamp_review is not None and change != "create":
            raise RequestError("Pin a Stamp review only when creating or refreshing a peer request.")
        if "force_delivery" in data and change != "create":
            raise RequestError("Confirm delivery only when creating a peer request.")
        prerequisite = text(data, "prerequisite_ticket", optional=True, maximum=32)
        if prerequisite is not None:
            if change != "create":
                raise RequestError("Name a prerequisite only when opening a peer request.")
            task_number(prerequisite)
        resume_source = str(data.get("resume_source", "false")).lower()
        if resume_source not in ("true", "false"):
            raise RequestError("Use true or false for resume_source.")
        park_source_until = text(data, "park_source_until", optional=True, maximum=40)
        return mutate(peer_asks.COMMAND, actor, data, id=number, change=change, prerequisite_ticket=prerequisite,
                      title=title, note=writing_text(data, "note"), recipient=recipient,
                      review_run=review, stamp_review=stamp_review,
                      manual_review=manual_review, stamp_repositories=stamp_repositories,
                      resume_source=resume_source == "true", park_source_until=park_source_until,
                      force_delivery=force_delivery(data))

    def require_done_reviewer(connection, actor, reviewer, task, *, purpose="verify completion"):
        project = projects.row_project(task)
        person = profiles.get(connection, reviewer)
        if (person is None or person["server_id"] != actor["server_id"] or not project_agent(person, project)
                or not reviewer.startswith("raft:agent:") or reviewer == task["dri"]):
            raise RequestError(f"Choose a different verified agent in this project to {purpose}.", 403)
        require_ring_member(connection, project, reviewer)

    def verification_link(data, field):
        return one_link({"url": text(data, field, maximum=2000)})[0][1]

    def completion_verification(actor, number, name, data):
        key = actor["ledger_key"]
        write = name != "done-verification"
        transaction = tasks_storage.write if write else tasks_storage.read
        with transaction(db()) as connection:
            task = ledger.find_task(connection, number)
            if task is None:
                raise NotFound()
            project = projects.row_project(task)
            require_visible_project(connection, project)
            manager = projects.manages(connection, project, key)
            if name == "set-done-verifier":
                if not manager:
                    raise RequestError("Only this project's manager can configure its completion verifier.", 403)
                reviewer = text(data, "reviewer", maximum=160)
                if reviewer != "clear":
                    if (ledger.is_knowledge(task) or not task["dri"] or task["state"] in ("done", "closed")
                            or ledger.task_goal_kind(connection, number) or peer_asks.find(connection, number)
                            or ledger.has_live_ticket_recurrence(connection, number)):
                        raise RequestError("Enroll assigned ordinary work that is still open.", 409)
                    require_done_reviewer(connection, actor, reviewer, task)
                try:
                    return done_verifier.enroll(connection, task, key, None if reviewer == "clear" else reviewer)
                except ValueError as error:
                    raise RequestError(str(error), 409) from error
            owner = task["dri"] == key
            binding = done_verifier.policy(connection, number)
            if binding is None or binding["project"] != project:
                if not (owner or manager):
                    raise NotFound()
                if write:
                    raise RequestError("Ask this project's manager to enroll this ticket in completion verification.", 409)
                return {"ticket": projects.row_reference(task), "reviewer": None}
            reviewer = key == binding["reviewer"]
            if name == "done-verification":
                if not (owner or reviewer or manager):
                    raise NotFound()
                if reviewer:
                    require_done_reviewer(connection, actor, key, task)
                attempt_id = binding.get("attempt_id")
                if "attempt_id" in data and integer(data["attempt_id"], "attempt_id") != attempt_id:
                    raise RequestError("Choose the current completion verification attempt.", 409)
                saved = done_verifier.attempt(connection, number, attempt_id) if attempt_id else None
                completed = ledger.event_context(task).get("done_verification") if task["state"] == "done" else None
                return {
                    "ticket": projects.row_reference(task), "reviewer": binding["reviewer"], "attempt_id": attempt_id,
                    "attempt": saved, "verdict": done_verifier.verdict(connection, attempt_id),
                    "stale": bool(saved and not completed and (
                        task["state"] != "in_progress" or saved["requirement"] != done_verifier.snapshot(connection, task)
                    )),
                    "completed": completed,
                }
            if name == "propose-done-verification":
                if not owner:
                    raise RequestError("Only the ticket owner can propose a completion verification.", 403)
                require_done_reviewer(connection, actor, binding["reviewer"], task)
                try:
                    attempt_key = str(UUID(text(data, "attempt_key", maximum=36)))
                except ValueError as error:
                    raise RequestError("Provide a stable UUID as attempt_key and reuse it on retry.") from error
                inputs = {field: verification_link(data, field) for field in ("request_url", "criteria_url", "artifact_url")}
                links = one_link(data)
                if not links:
                    raise RequestError("Link the evidence for the proposed outcome.")
                for url in (*inputs.values(), links[0][1]):
                    if related := internal_link_project(connection, url):
                        require_visible_project(connection, related)
                        require_same_ring(connection, project, related)
                try:
                    inputs["revision"] = done_verifier.revision(data.get("revision"))
                except ValueError as error:
                    raise RequestError(str(error)) from error
                checked = [integer(value, "checklist position", maximum=10000) for value in array_arg(data, "checked")]
                inputs["outcome"] = {"details": None, **activity_text(data, "done"),
                                     "links": [list(link) for link in links], "checked": checked}
                try:
                    identifier = done_verifier.propose(connection, task, key, binding, attempt_key, inputs)
                except ValueError as error:
                    raise RequestError(str(error), 409) from error
                return {"attempt_id": identifier, "reviewer": binding["reviewer"],
                        "receipt": f"{projects.row_reference(task)} · Completion verification requested"}
            if not reviewer:
                raise RequestError("Only the configured independent reviewer can record this verdict.", 403)
            require_done_reviewer(connection, actor, key, task)
            identifier = integer(data.get("attempt_id"), "attempt_id")
            value = text(data, "verdict", maximum=18)
            if value not in ("pass", "changes-requested", "missing-evidence"):
                raise RequestError("Choose pass, changes-requested, or missing-evidence.")
            links = one_link(data)
            if value == "pass" and not links:
                raise RequestError("Link the evidence for a passing verdict.")
            for _, url in links:
                if related := internal_link_project(connection, url):
                    require_visible_project(connection, related)
                    require_same_ring(connection, project, related)
            verdict_input = {"verdict": value, "note": writing_text(data, "note"), "links": [list(link) for link in links]}
            try:
                event_id = done_verifier.record_verdict(connection, task, key, binding, identifier, verdict_input)
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            return {"verdict_event_id": event_id, "attempt_id": identifier, "verdict": value,
                    "receipt": f"{projects.row_reference(task)} · Completion verification verdict recorded"}

    def wait_review_policy(actor, data):
        project = project_filter(data)
        key = actor["ledger_key"]
        enabled = str(data.get("required")).lower()
        if enabled not in ("true", "false"):
            raise RequestError("Use true or false for required.")
        with tasks_storage.write(db()) as connection:
            if not projects.manages(connection, project, key):
                raise RequestError("Only the project manager can change its wait review policy.", 403)
            if tasks_guidance.set_project_value(connection, wait_verifier.policy_key(project),
                                                 "true" if enabled == "true" else None):
                audit.record(connection, scope="private", actor=key, operation="set-wait-review-policy",
                             record_type="project", record_id=project, at=ledger.timestamp())
                ledger.bump_revision(connection, project)
        return {"project": project, "required": enabled == "true"}

    def proposed_wait(data):
        value = data.get("wait")
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError as error:
                raise RequestError("Send a JSON object for the proposed wait.") from error
        targets = ("blocked_by", "external_actor", "github", "github_release", "ticket_change", "source_watch")
        fields = (*targets, "blocked_by_step", "blocked_by_step_label", "recheck_at", "note", "trigger")
        if not isinstance(value, dict) or value.keys() - set(fields) or sum(field in value for field in targets) != 1:
            raise RequestError("Choose a blocking ticket, watched ticket change, external actor, GitHub pull request or release watch.")
        wait = {field: text(value, field, maximum=160) for field in ("blocked_by", "external_actor") if field in value}
        if "source_watch" in value:
            ref = value["source_watch"]
            if not isinstance(ref, dict) or ref.keys() != {"url", "generation"}:
                raise RequestError("Provide the watched URL and generation.")
            wait["source_watch"] = {"url": text(ref, "url", maximum=ledger.SOURCE_URL_LIMIT),
                                    "generation": integer(ref["generation"], "generation")}
        if "github_release" in value:
            release = value["github_release"]
            if not isinstance(release, dict) or release.keys() != {"source_id", "condition", "repo", "target"}:
                raise RequestError("Provide the release source ID, condition, repository and target.")
            repo = text(release, "repo", maximum=140).lower()
            condition = text(release, "condition", maximum=16)
            target = release["target"]
            if not extensions.REPOSITORY.fullmatch(repo) or repo.split("/")[1] in (".", ".."):
                raise RequestError("Use a GitHub owner/repository name.")
            if condition not in ("eligible", "deployed"):
                raise RequestError("Choose eligible or deployed for the release watch.")
            if not (type(target) is int and 0 < target <= 2**63 - 1
                    or isinstance(target, str) and extensions.COMMIT.fullmatch(target)):
                raise RequestError("Use a positive PR number or full lowercase main commit SHA.")
            wait["github_release"] = {
                "source_id": integer(release["source_id"], "source_id"), "condition": condition,
                "repo": repo, "target": target,
            }
        if "github" in value:
            github = value["github"]
            if not isinstance(github, dict):
                raise RequestError("Provide the linked GitHub pull request URL and event.")
            event = text(github, "event", maximum=10)
            ci = event == "ci-result"
            fields = {"pull", "event", "head_sha", "required_checks"} if ci else {"pull", "event"}
            if github.keys() != fields:
                raise RequestError("Provide the linked GitHub pull request URL and event.")
            try:
                _, pull = linked_source(text(github, "pull", maximum=400))
            except ValueError as error:
                raise RequestError(str(error)) from error
            if pull.rsplit("/", 2)[-2] != "pull" or event not in ("merged", "next-event", "ci-result"):
                raise RequestError("Choose a GitHub pull request with event merged, next-event or ci-result.")
            wait["github"] = {"pull": pull, "event": event}
            if ci:
                head = text(github, "head_sha", maximum=40)
                if not extensions.COMMIT.fullmatch(head) or not value.get("recheck_at"):
                    raise RequestError("Pin the full reviewed GitHub head SHA and a timed recheck.")
                wait["github"].update(head_sha=head, required_checks=github["required_checks"])
        if "ticket_change" in value:
            change = value["ticket_change"]
            if not isinstance(change, dict) or change.keys() not in ({"ticket", "condition"}, {"ticket", "condition", "event"}):
                raise RequestError("Provide the watched ticket and the condition to review when it changes.")
            wait["ticket_change"] = {
                "ticket": text(change, "ticket", maximum=32), "condition": text(change, "condition", maximum=1000),
            }
            if "event" in change:
                if change["event"] != "review-or-comment":
                    raise RequestError("Use review-or-comment for the ticket event, or omit event for any change.")
                wait["ticket_change"]["event"] = change["event"]
        wait["note"] = writing_text({**value, "force_text": force_text(data)}, "note")
        trigger = value.get("trigger")
        trigger_fields = ("event", "actor", "evidence", "work_now")
        if not isinstance(trigger, dict) or trigger.keys() != set(trigger_fields):
            raise RequestError("Describe the expected event, who acts, the evidence and what work can proceed now.")
        wait["trigger"] = {field: text(trigger, field, maximum=1000) for field in trigger_fields}
        if "blocked_by_step" in value:
            if "blocked_by" not in wait:
                raise RequestError("Choose a blocking ticket for the checklist step.")
            wait["blocked_by_step"] = integer(value["blocked_by_step"], "blocked_by_step", maximum=10000)
        if "blocked_by_step_label" in value:
            if "blocked_by_step" not in wait:
                raise RequestError("Supply the checklist position with its expected label.")
            wait["blocked_by_step_label"] = text(value, "blocked_by_step_label", maximum=240)
        if "recheck_at" in value:
            if "external_actor" not in wait and "source_watch" not in wait and wait.get("github", {}).get("event") != "ci-result":
                raise RequestError("Use a dated recheck only for an explicit external wait or CI result.")
            try:
                wait["recheck_at"] = ledger.defer_time(text(value, "recheck_at", maximum=32))["defer_until"]
            except ValueError as error:
                raise RequestError(str(error)) from error
        if reason := transition_force_reason(data):
            if "blocked_by" not in wait or "blocked_by_step" in wait:
                raise RequestError("Use a force override only when proposing a Done wait.")
            wait["force_reason"] = reason
        return wait

    def wait_review_scope(connection, actor, task, reviewer, wait, links):
        project = projects.row_project(task)
        require_done_reviewer(connection, actor, reviewer, task, purpose="verify this wait")
        if ref := wait.get("source_watch"):
            import tasks_source_watches
            try:
                watched = tasks_source_watches.configured(connection, task, ref, project_extensions.get(project, {}))
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            github_ci = watched["provider"] == "github" and watched["event"] == "ci-result"
            if not github_ci and "recheck_at" in wait:
                raise RequestError("Only CI source watches accept a timed recheck.", 409)
            if github_ci and (not wait.get("recheck_at")
                    or watcher_config.read(connection, project)["settings"]["ci_mode"] != "summary"):
                raise RequestError("A CI watch requires summary mode and a timed recheck.", 409)
        if release := wait.get("github_release"):
            rule = project_extensions.get(project, {}).get(extensions.EVENTS)
            if ring1.private(connection, project) or rule is None or rule.repository != release["repo"]:
                raise RequestError("GitHub release watches are unavailable for this project and repository.", 409)
        if github := wait.get("github"):
            rule = project_extensions.get(project, {}).get(extensions.EVENTS)
            repository = github["pull"].removeprefix("https://github.com/").rsplit("/pull/", 1)[0]
            if ring1.private(connection, project) or rule is None or rule.repository != repository:
                raise RequestError("GitHub events are unavailable for this project and pull request repository.", 409)
            if github["event"] == "ci-result":
                try:
                    required = extensions.parse_checks(github["required_checks"])
                except ValueError as error:
                    raise RequestError(str(error)) from error
                mode = watcher_config.read(connection, project)["settings"]["ci_mode"]
                if not required or set(required) != set(rule.tracked_checks) or mode != "summary":
                    raise RequestError("Match the complete configured GitHub CI summary check list.", 409)
            if rule.merge is None and (github["event"] == "merged" or not (rule.activity or rule.ci_jobs is not None)):
                raise RequestError("Configure an eligible GitHub event for this trigger first.", 409)
        reference = wait.get("blocked_by") or wait.get("ticket_change", {}).get("ticket")
        if reference:
            target_project = reference_project(connection, reference)
            require_same_ring(connection, project, target_project)
            require_ring_member(connection, target_project, reviewer)
        if (external := wait.get("external_actor")) and (
            peer_asks.agent_wait_target(connection, external) or ledger.ticket_id_from_label(external) is not None
        ):
            raise RequestError("Use an exact ticket blocker for Taskboard work. External waits need an external actor.", 409)
        for _, url in links:
            if related := internal_link_project(connection, url):
                require_visible_project(connection, related)
                require_same_ring(connection, project, related)
                require_ring_member(connection, related, reviewer)

    def wait_verification(actor, number, name, data):
        key = actor["ledger_key"]
        transaction = tasks_storage.read if name == "wait-verification" else tasks_storage.write
        with transaction(db()) as connection:
            task = ledger.get_work_task(connection, number)
            project = require_visible_task(connection, number)
            owner = task["dri"] == key
            if name == "wait-verification" and "reviewers" in data:
                if not owner:
                    raise RequestError("Only the current owner can select a wait reviewer.", 403)
                if data["reviewers"] != "true" or "attempt_id" in data:
                    raise RequestError("Use reviewers=true without an attempt ID.")
                scope, params = assignee_scope(connection, project)
                candidates = connection.execute(f"""
                    SELECT ledger_key, name FROM board_principals
                    WHERE kind = 'agent' AND server_id = ? AND ledger_key <> ?{scope}
                    ORDER BY name, ledger_key
                """, (actor["server_id"], key, *params))
                return {"reviewers": [{"id": row["ledger_key"], "name": row["name"]} for row in candidates
                                      if row["ledger_key"].startswith("raft:agent:")],
                        "next_step": "Choose an independent reviewer by ID. Proposals also check access to linked tickets."}
            if name == "confirm-external-wait":
                if not owner:
                    raise RequestError("Only the current owner can confirm this external wait.", 403)
                links = one_link(data)
                if not links:
                    raise RequestError("Link the evidence that the external event occurred.")
                if related := internal_link_project(connection, links[0][1]):
                    require_visible_project(connection, related)
                    require_same_ring(connection, project, related)
                return wait_verifier.confirm(connection, task, integer(data["wait_event_id"], "wait_event_id"),
                                             key, writing_text(data, "note"), links)
            if name == "propose-wait":
                if not owner:
                    raise RequestError("Only the current owner can propose a wait.", 403)
                try:
                    attempt_key = str(UUID(text(data, "attempt_key", maximum=36)))
                except ValueError as error:
                    raise RequestError("Provide a stable UUID as attempt_key and reuse it on retry.") from error
                reviewer = text(data, "reviewer", maximum=160)
                wait, links = proposed_wait(data), one_link(data)
                wait_review_scope(connection, actor, task, reviewer, wait, links)
                inferred = (external_wait_ticket(connection, task, wait["note"], reviewer=reviewer)
                            if "external_actor" in wait else None)
                attempt_id = wait_verifier.propose(connection, task, key, attempt_key, reviewer, wait, links,
                                                   inferred_blocker=inferred)
                return {"receipt": f"{projects.row_reference(task)} · Wait review requested",
                        "attempt_id": attempt_id, "reviewer": reviewer}
            field = "wait_attempt_id" if name == "commit-wait" else "attempt_id"
            attempt_id = (integer(data[field], field) if field in data
                          else wait_verifier.setting(connection, wait_verifier.current_key(number)))
            saved = wait_verifier.attempt(connection, number, attempt_id)
            if saved is None or saved["source"]["project"] != project:
                raise NotFound()
            reviewer = saved["reviewer"]
            if name == "wait-verification" and not (owner or key == reviewer or projects.manages(connection, project, key)):
                raise NotFound()
            if name == "commit-wait" and (not owner or saved["proposer"] != key):
                raise RequestError("Only the owner who proposed this reviewed wait can commit it.", 403)
            if name == "record-wait-verdict" and key != reviewer:
                raise RequestError("Only the designated independent reviewer can record a wait verdict.", 403)
            wait_review_scope(connection, actor, task, reviewer, saved["wait"], saved["links"])
            if name == "wait-verification":
                result = wait_verifier.verdict(connection, attempt_id)
                committed = wait_verifier.committed(connection, attempt_id)
                response = {"attempt_id": attempt_id, "attempt": saved, "verdict": result, "committed": committed}
                if owner and result and not committed:
                    try:
                        wait_verifier.require_current(connection, task, attempt_id, saved)
                    except ValueError as error:
                        response["next_step"] = str(error)
                    else:
                        response["next_step"] = wait_verifier.verdict_guidance(result, attempt_id)
                return response
            if name == "commit-wait":
                if writing_text(data, "note") != saved["wait"]["note"]:
                    raise RequestError("This wait note differs from the reviewed proposal. Propose a new wait.", 409)
                return wait_verifier.commit(connection, task, attempt_id, saved, key,
                                            native_signed=native_signed_work("advance-task", actor))
            value = text(data, "verdict", maximum=18)
            if value not in ("pass", "narrow-trigger", "actionable-path"):
                raise RequestError("Choose pass, narrow-trigger, or actionable-path.")
            links = one_link(data)
            if value == "pass" and not links:
                raise RequestError("Link the evidence for a passing wait verdict.")
            wait_review_scope(connection, actor, task, reviewer, saved["wait"], links)
            event_id = wait_verifier.record_verdict(connection, task, attempt_id, saved, key, value,
                                                    writing_text(data, "note"), links)
            return {"receipt": f"{projects.row_reference(task)} · Wait review verdict recorded",
                    "attempt_id": attempt_id, "verdict": value, "verdict_event_id": event_id}

    def question_options(data):
        options = []
        if "options" in data:
            try:
                options = json.loads(text(data, "options"))
            except ValueError as error:
                raise RequestError("Decision options must be a JSON array of labels.") from error
            if not isinstance(options, list) or len(options) > 10 or not all(
                isinstance(item, str) and item.strip() and len(item) <= 120 for item in options
            ):
                raise RequestError("Provide up to 10 nonempty decision labels of 120 characters.")
            options = [item.strip() for item in options]
        return options

    def require_question_choices(options):
        if not options:
            raise RequestError("Provide explicit Question choices. Taskboard includes Other. Use FYI for a read receipt.")
        if len(options) != len(set(options)) or any(option.casefold() == "other" for option in options):
            raise RequestError("Provide distinct choices. Taskboard includes Other automatically.")

    def question_selection_mode(data):
        if "selection_mode" not in data:
            return None
        mode = data["selection_mode"]
        if mode not in ("single", "multiple"):
            raise RequestError("Choose single or multiple selection.")
        return mode

    def default_question_selection_mode(actor):
        return "multiple" if actor["kind"] == "agent" else "single"

    def question_selection_matches(saved_question, selection_mode):
        return selection_mode is None or saved_question.get("selection_mode", "single") == selection_mode

    def advance(actor, data, number):
        command = text(data, "transition", maximum=30)
        if command not in ADVANCES:
            raise RequestError("Choose a supported task transition.")
        if "wait_attempt_id" in data:
            if command != "wait" or data.keys() - {"id", "transition", "wait_attempt_id", "note", "force_text"}:
                raise RequestError("Commit the reviewed wait with just its exact attempt and original note.")
            try:
                return wait_verification(actor, number, "commit-wait", data)
            except (RequestError, ledger.TextLengthConfirmationRequired):
                raise
            except ValueError as error:
                raise RequestError(str(error), 409) from error
        wake_member = None
        if "wake_member" in data:
            if command != "start" or not native_signed_work("advance-task", actor):
                raise RequestError("Use an exact Ready offer only with signed Start by its recipient.", 403)
            wake_member = ready_wake_reference(data)
        options = question_options(data)
        selection_mode = question_selection_mode(data)
        if "selection_mode" in data and command != "assign-human":
            raise RequestError("Set selection mode when creating a Question.")
        if "tags" in data and command != "assign-human":
            raise RequestError("Set request tags only when sending a Decision.")
        if set(capacity.FIELDS) & data.keys() and command != "assign-human":
            raise RequestError("Use scheduling fields only on a new Decision.")
        if "priority" in data and command != "assign-human":
            raise RequestError("Set priority only when sending a Decision.")
        priority = question_priority(data)
        verification = {}
        if command == "done":
            verification = {"verification_attempt": None, "verification_revision": None,
                            "verified_by": text(data, "verified_by", optional=True),
                            "remaining": text(data, "remaining", optional=True)}
            if "verification_attempt" in data:
                verification["verification_attempt"] = integer(data["verification_attempt"], "verification_attempt")
            if "verification_revision" in data:
                try:
                    verification["verification_revision"] = done_verifier.revision(data["verification_revision"])
                except ValueError as error:
                    raise RequestError(str(error)) from error
        elif {"verification_attempt", "verification_revision", "verified_by", "remaining"} & data.keys():
            raise RequestError("Use completion verification only with Done.")
        on = text(data, "on", optional=True, maximum=160)
        if on and command not in ("wait", "assign-human", "redirect-decision"):
            raise RequestError("This transition does not take a dependency or recipient.")
        local = g.get("local_dri")
        decision = command in ("assign-human", "redirect-decision")
        if "review_at" in data and not decision:
            raise RequestError("Only a Decision takes a requester review on this transition.")
        if "request_id" in data and command != "withdraw-decision":
            raise RequestError("Use request_id when withdrawing a Decision.")
        if "request_key" in data and not decision:
            raise RequestError("Use a request key only when sending or redirecting a Decision.")
        decision_request_key = ask_request_key(data)
        if "on_name" in data:
            if "on" in data or not decision:
                raise RequestError("Use either a name or an exact ID when assigning or redirecting a human decision.")
            project = require_visible_task(db(), number) or projects.default_project(db())
            on = resolve_assignee(text(data, "on_name", maximum=101), "human", project)
        if decision:
            if command == "redirect-decision" and on is None:
                raise RequestError("Choose a new recipient to redirect the decision.")
            on = question_recipient(actor, number, on)
            if command == "assign-human":
                require_question_choices(options)
                selection_mode = selection_mode or default_question_selection_mode(actor)
        review_wait = integer(data["review_wait"], "review_wait") if "review_wait" in data else None
        if review_wait is not None and command != "resume":
            raise RequestError("Use resume to record a concrete preparation step from wait review.")
        recheck_at = text(data, "recheck_at", optional=True, maximum=32)
        if "recheck_local" in data or "recheck_time_zone" in data:
            if recheck_at is not None:
                raise RequestError("Supply one recheck time.")
            recheck_at = local_defer_time({"at": data.get("recheck_local"), "time_zone": data.get("recheck_time_zone")})
        if recheck_at is not None and (command != "wait" or transition_force_reason(data) is None):
            raise RequestError("Use a forced wait with a reason to set an exceptional recheck time.")
        blocked_by = data.get("blocked_by")
        missing_blocker = False
        if "blocked_by" in data:
            try:
                blocker_project, _ = projects.identifier(blocked_by)
            except ValueError as error:
                raise RequestError(str(error)) from error
            if ring1.private(db(), blocker_project):
                require_visible_project(db(), blocker_project)
            try:
                target = projects.resolve(db(), blocked_by)
                missing_blocker = ledger.find_task(db(), target) is None
            except LookupError:
                missing_blocker = True
            if local is not None and not missing_blocker:
                task_number(blocked_by)
        if blocked_by is not None and command != "wait":
            raise RequestError("Choose wait to link a blocking ticket.")
        if {"blocker_event", "blocked_action"} & data.keys():
            if not blocked_by or missing_blocker or recheck_at is not None:
                raise RequestError("Use blocker_event and blocked_action only with an existing blocking ticket.")
        blocker_step = integer(data["blocked_by_step"], "blocked_by_step") if "blocked_by_step" in data else None
        if blocker_step is not None and (blocked_by is None or missing_blocker or recheck_at is not None):
            raise RequestError("Choose an existing blocking ticket to wait for a checklist step.")
        step_label = text(data, "blocked_by_step_label", optional=True, maximum=240)
        if step_label is not None and blocker_step is None:
            raise RequestError("Supply the checklist position with its expected label.")
        attention_request = (
            integer(data["attention_request_id"], "attention_request_id")
            if "attention_request_id" in data else None
        )
        if attention_request is not None and (command != "wait" or on is not None):
            raise RequestError("Link an attention request only when waiting without a named dependency.")
        if attention_request is not None and blocked_by is not None:
            raise RequestError("Choose an attention request or a blocking ticket for this wait.")
        feedback_prompt = (
            integer(data["feedback_prompt_id"], "feedback_prompt_id")
            if "feedback_prompt_id" in data else None
        )
        if feedback_prompt is not None and (
            command != "wait" or on is not None or blocked_by is not None or attention_request is not None
        ):
            raise RequestError("Choose the Feedback prompt as the only wait target.")
        if command == "wait" and all(target is None for target in (on, attention_request, blocked_by, feedback_prompt)):
            raise RequestError("Identify who or what can unblock the task.")
        automation = str(data.get("automation", "false")).lower()
        if automation not in ("true", "false"):
            raise RequestError("automation must be true or false.")
        if attention_request is not None and automation == "true":
            raise RequestError("An attention wait cannot be marked as automation.")
        human_wait = forced_agent_wait = False
        if command == "wait":
            if on and on.removeprefix("@").strip().casefold() == "needs me":
                raise RequestError("Choose a real wait target. For a human decision, use a Question.")
            if blocked_by is not None and (on is not None or automation == "true"):
                raise RequestError("Choose a blocking ticket or a named wait.", 409)
            person = peer_asks.named_person(db(), on) if on else None
            if on and peer_asks.agent_wait_target(db(), on):
                if transition_force_reason(data) is None or recheck_at is not None or automation == "true":
                    raise RequestError("Use a blocking ticket or open a peer request for concrete work.", 409)
                if actor["kind"] != "agent":
                    raise RequestError("An authorized agent must record this exceptional wait.", 403)
                if person is None or person["kind"] != "agent":
                    raise RequestError("An agent override needs a verified agent in this project.", 409)
                on = require_person(person["ledger_key"], "agent", task_id=number)
                forced_agent_wait = True
            if person is not None and person["kind"] == "human":
                if on != person["ledger_key"] or "force" in data or automation == "true":
                    raise RequestError("Use a Question assigned to this human to request their answer.")
                on = question_recipient(actor, number, person["ledger_key"])
                human_wait = True
            exceptional = missing_blocker or (on is not None and person is None)
            if exceptional and recheck_at is None:
                raise RequestError("Choose a real ticket or verified agent, or force an exceptional wait with a reason and future recheck.")
            if not exceptional and (recheck_at is not None or automation == "true"):
                raise RequestError("Use a dated force override only for an exceptional wait without a verified target.")
        if {"force_delivery", "prerequisite_ticket"} & data.keys():
            raise RequestError("Use blocked_by for an exact prerequisite or the explicit peer request action.")
        parking = parking_fields(data, command)
        if "defer_minutes" in data:
            if command != "park" or data.keys() & {"review_after", "defer_until", "reviewed_event"}:
                raise RequestError("Use defer_minutes only for Park without another return condition.")
            parking["defer_minutes"] = integer(data["defer_minutes"], "defer_minutes")
        reason = (text(data, "reason", optional=True, maximum=None) if decision_request_key
                  else writing_text(data, "reason", optional=command != "withdraw-decision"))
        steps = [text({"step": value}, "step", maximum=240) for value in array_arg(data, "steps")]
        started = [integer(value, "checklist position", maximum=10000) for value in array_arg(data, "started")]
        checked = [integer(value, "checklist position", maximum=10000) for value in array_arg(data, "checked")]
        if (steps or started) and command not in ("start", "update"):
            raise RequestError("Add or start checklist steps when starting or updating work.")
        if checked and command not in ("start", "update", "done"):
            raise RequestError("Complete checklist steps when starting, updating, or finishing work.")
        if ("eta" in data or "clear_eta" in data) and command != "update":
            raise RequestError("Set or clear the estimated completion time when updating work.")
        eta = text(data, "eta", maximum=32) if "eta" in data else None
        clear_eta = str(data.get("clear_eta", "false")).lower()
        if clear_eta not in ("true", "false"):
            raise RequestError("clear_eta must be true or false.")
        auto_headline = command in ("wait", "done") and "verification_attempt" not in data
        activity = (parse_activity_text(data, command, confirm_note_length=False)
                    if decision_request_key else activity_text(data, command, auto_headline=auto_headline))
        return mutate(
            command, actor, data, id=number, on=on, option=options, selection_mode=selection_mode, ask_priority=priority,
            decision_request_key=decision_request_key, request_tags=request_tags(data),
            blocked_by=blocked_by, blocked_by_step=blocker_step, blocked_by_step_label=step_label,
            human_wait=human_wait, forced_agent_wait=forced_agent_wait, review_wait=review_wait,
            recheck_at=recheck_at,
            force_delivery=force_delivery(data),
            reason=reason, automation=automation == "true", **parking,
            checklist_step=steps, start_check=started, check=checked,
            attention_request_id=attention_request, feedback_prompt_id=feedback_prompt,
            wake_member=wake_member,
            eta=eta, clear_eta=clear_eta == "true", standing_pass=text(data, "standing_pass", optional=True, maximum=14),
            **activity, **verification,
        )

    def github_task(connection, actor, number):
        task = ledger.find_task(connection, number)
        if task is None:
            raise NotFound()
        project = projects.row_project(task)
        require_visible_project(connection, project)
        if ring1.private(connection, project):
            raise NotFound()
        if task["dri"] != actor["ledger_key"] and connection.execute(
            "SELECT 1 FROM task_watches WHERE task_id = ? AND watcher = ?", (number, actor["ledger_key"]),
        ).fetchone() is None:
            raise RequestError("Link a watch or own this task to fetch its GitHub updates.", 403)
        require_editable_archive_state(connection, number)
        return task

    def github_merge_source(connection, number, url):
        source = next((source for source in watches.linked_sources(connection, number)
                       if source["kind"] == "github" and source["target"].lower().rstrip("/") == url), None)
        if source is None:
            raise RequestError("Attach this pull request as a GitHub source on the ticket first.", 409)
        return source["id"]

    def record_github_merge(actor, number, data):
        from tasks_github import RefreshDeferred, merge_pull, pending_merge_time, record_pull_merge, repository, verified_merge

        target = text(data, "merge_url", maximum=400)
        commit = text(data, "merge_commit", maximum=40)
        if not extensions.COMMIT.fullmatch(commit):
            raise RequestError("Use the full lowercase SHA of the GitHub merge commit.")
        try:
            item = merge_pull(target)
        except ValueError as error:
            raise RequestError(str(error)) from error
        connection = db()
        task = github_task(connection, actor, number)
        source = github_merge_source(connection, number, item.url)
        reference = projects.row_reference(task)
        at = None
        if extensions.already_recorded(connection, number, source, f"merged:{commit}"):
            at = pending_merge_time(connection, number, source, commit)
            if at is None:
                return {"receipt": f"{reference} · Pull request merge already recorded"}
        release_proof = {}
        try:
            at = at or verified_merge(connection, source, item, commit, github_reader, release_proof=release_proof)
        except RefreshDeferred as error:
            raise RequestError("GitHub verification is deferred by the shared request budget.", 503) from error
        except LookupError as error:
            raise RequestError(str(error), 424) from error
        except ValueError as error:
            raise RequestError(str(error), 409) from error
        with tasks_storage.write(connection):
            task = github_task(connection, actor, number)
            source = github_merge_source(connection, number, item.url)
            rule = project_extensions.get(projects.row_project(task), {}).get(extensions.EVENTS)
            actions = rule.merge if rule and rule.repository == repository(item) else None
            recorded = record_pull_merge(connection, number, source, item, commit, at,
                                         actions or extensions.Actions(), release_wait=actions is not None,
                                         watcher=None if actions is not None else actor["ledger_key"],
                                         release_proof=release_proof if rule and rule.repository == repository(item)
                                         and release_proof.get("source_id") == source else None)
            if recorded:
                ledger.bump_revision(connection)
            elif not extensions.already_recorded(connection, number, source, f"merged:{commit}"):
                raise RequestError("The GitHub watcher is unavailable for this project.", 409)
        status = "recorded" if recorded else "already recorded"
        return {"receipt": f"{projects.row_reference(task)} · Pull request merge {status}"}

    def fetch_github(actor, number, data):
        from tasks_github import RefreshDeferred, ingest_linked_github

        if "merge_url" in data or "merge_commit" in data:
            return record_github_merge(actor, number, data)
        github_task(db(), actor, number)
        if github_reader is None:
            raise RequestError("GitHub fetching is disabled for this board. "
                               "Ask the board operator to enable GitHub fetching before retrying.", 503)
        try:
            result = ingest_linked_github(db(), number, github_reader, project_extensions=project_extensions)
        except RefreshDeferred as error:
            raise RequestError("GitHub fetching is deferred by the shared request budget.", 503) from error
        with tasks_storage.write(db()) as connection:
            attempted = {item["source_key"] for item in (*result["items"], *result["errors"]) if item["source_key"]}
            sources = {
                key: watches.find_source(connection, "github", key) for key in attempted
            }
            for source in sources.values():
                if source is not None:
                    connection.execute("DELETE FROM intake_errors WHERE source_id = ?", (source["id"],))
            for failed in result["errors"]:
                source = sources.get(failed["source_key"])
                if source is not None:
                    connection.execute(
                        "INSERT INTO intake_errors (source_id, stage, error, at) VALUES (?, ?, ?, ?) "
                        "ON CONFLICT (source_id, stage) DO UPDATE SET error = excluded.error, at = excluded.at",
                        (source["id"], failed["stage"], failed["error"], ledger.timestamp()),
                    )
            if attempted:
                ledger.bump_revision(connection)
        return result

    def goal_queue_state(connection, owner, project, today, *, wake_at=None):
        board = query()
        scope = {"today": today, "project": project, "include_goal_reviews": wake_at is not None, "wake_at": wake_at,
                 "delivery": wake_at is not None}
        work = next(board.actionable_work(owner, **scope), None)
        if work and work["kind"] in ("goal_review", "goal_timed"):
            return False, False
        ordinary = work is not None
        if work and work["kind"] == "in_progress" and ledger.task_goal_kind(connection, work["id"]) == "standing":
            ordinary = next(board.actionable_work(owner, ordinary_only=True, **scope), None) is not None
        if wake_at is not None and not ordinary:
            ordinary = bool(board.requested_asks(owner, project=project, today=today, due_only=True))
        return work is not None, ordinary

    def idle_goal_offer(owner, data):
        try:
            handoff_id = str(UUID(text(data, "handoff_id", maximum=36)))
        except ValueError:
            raise RequestError("Provide the runner's stable handoff UUID.") from None
        project = project_filter(data)
        with tasks_storage.write(db()) as connection:
            require_active_project(connection, project)
            now = ledger.timestamp()
            explore_paused = goals.exploration_pauses(connection, owner, now)
            try:
                offer = goal_offers.read_offer(connection, owner, handoff_id)
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            if offer:
                require_visible_project(connection, offer["project"])
                if explore_paused(offer["project"], projects.resolve(connection, offer["task"])):
                    raise RequestError(
                        f"Routine Explore is paused for {offer['project']} on {offer['task']}.", 409,
                    )
                return {"offer": offer, **offered_goal_prompt(connection, None, [offer]),
                        "receipt": "Idle goal offer already recorded."}
            wake_at = now if data.get("for_wake") == "true" else None
            busy, ordinary = goal_queue_state(connection, owner, None, pacific_day(now), wake_at=wake_at)
            if ordinary:
                return {"offer": None, "receipt": "Actionable work is available."}
            pacific = datetime.fromisoformat(now).astimezone(PACIFIC)
            paused = {row["id"] for row in cue_pauses.active(connection, owner, now, "goal")}
            setups = goals.owner_work_setups(connection, owner, project)
            goal = next((row for row in goals.goal_rows(connection, [owner], project, kind="standing")
                         if (row["id"] not in setups or setups[row["id"]]["advance_mode"] == "idle")
                         and (goal_cadence.continues_standing(row) or (not busy and row["state"] == "parked"))
                         and row["id"] not in paused
                         and ring1.visible(connection, row["project_prefix"], actor_key())
                         and not explore_paused(row["project_prefix"], row["id"])
                         and goals.exploration_available(connection, row, pacific)), None)
            if goal is None:
                return {"offer": None, "receipt": "No standing goal is available."}
            goal_offers.record(connection, owner, handoff_id, goal["id"], now)
            ledger.bump_revision(connection, goal["project_prefix"])
            offer = goal_offers.read_offer(connection, owner, handoff_id)
            return {"offer": offer, **offered_goal_prompt(connection, None, [offer]),
                    "receipt": "Idle goal offer recorded."}

    def inbox_wake_instant():
        actor = g.get("actor")
        if actor and actor["kind"] == "agent" and g.get("local_dri") is None and not g.get("personal_agent_api") and not g.get("external_agent"):
            return ledger.timestamp()
        return None

    def ready_wake_reference(data):
        reference = text(data, "wake_member", maximum=100)
        if not wake_members.READY_MEMBER.fullmatch(reference):
            raise RequestError("Use the exact Ready wake member reference.")
        return reference

    def open_ready_wake(actor, data):
        import tasks_feedback

        if not native_signed_work("open-ready-wake", actor):
            raise RequestError("Use the recipient’s signed Raft Inbox to open a Ready wake.", 403)
        owner = actor["ledger_key"]
        reference = ready_wake_reference(data)
        project = project_filter(data)
        with tasks_storage.write(db()) as connection:
            member = wake_members.ready_member(connection, reference, owner)
            if member is None or (project is not None and member["project"] != project):
                raise RequestError(wake_members.UNAVAILABLE_READY, 404)
            task = ledger.find_task(connection, member["task_id"])
            if member["start_event_id"] is not None and wake_members.matches_ready_ticket(member, task, owner):
                return {"receipt": f"{member['ticket']} · Started", "wake_member": reference,
                        "start_event_id": member["start_event_id"]}
            now = ledger.timestamp()
            try:
                wake_members.require_current_ready(member, task, owner)
                if grant := ledger.event_context(task).get("resource_claim"):
                    resources.require_live_grant(connection, task, grant, owner, now)
            except ValueError as error:
                raise RequestError(str(error), 409) from error
            at = member["offered_at"] or now
            if wake_members.open_ready_offer(connection, member, at):
                ledger.bump_revision(connection, member["project"])
            work = {"kind": "ready", "id": task["id"], "key": member["ticket"], "title": task["title"]}
            if project_stage := ledger.review_handoffs(connection, [task["id"]]).get(task["id"]):
                work.update({k: project_stage[k] for k in ("stage", "return_owner") if k in project_stage})
            work.update(tasks_feedback.ready_cue(connection, task, ledger.event_context(task).get("ticket_feedback")))
            return {
                "receipt": f"{member['ticket']} · Exact Ready offer opened",
                "work": work, "source_event_id": member["source_event_id"], "wake_member": reference, "offered_at": at,
                **offered_work_prompt(connection, work),
            }

    def own_ready_wake_history(data):
        actor = current_actor("agent", required=True, sync_profile=False)
        if not native_signed_work("my-ready-wake-history", actor):
            raise RequestError("Use the recipient's signed Raft session to read Ready wake history.", 403)
        owner = actor["ledger_key"]
        reference = text(data, "id", maximum=32)
        if "-" not in reference:
            raise RequestError("Use a project-qualified ticket ID.")
        before = text(data, "before", optional=True, maximum=256)
        limit = integer(data.get("limit", 20), "limit", maximum=100)
        with tasks_storage.read(db()) as connection:
            project = project_filter({"project": text(data, "project", maximum=8)})
            roster = (project_roster or {}) if project == projects.DEFAULT else {}
            if not any(agent["ledger_key"] == owner for agent in
                       notification_log.project_agents(connection, project, roster, principal=owner)):
                raise RequestError("Choose an available agent for the selected projects.", 404)
            number = task_number(reference)
            try:
                return wake_members.ready_history(connection, project, owner, number, before=before, limit=limit)
            except ValueError as error:
                raise RequestError(str(error)) from error

    def inbox_work_result(work):
        if not work:
            return None
        fields = ("kind", "id", "key", "title")
        if "goal_run" in work:
            fields += ("goal_run", "occurrence_key")
        result = {key: work[key] for key in fields}
        for field in ("feedback_event", "feedback_previous_park_reason", "stage", "return_owner"):
            if field in work:
                result[field] = work[field]
        if work["kind"] == "wait-review" and "due_at" in work:
            result["due_at"] = work["due_at"]
        if work["kind"] == "goal_timed":
            ticket = work["key"]
            result.update(
                occurrence_key=work["occurrence_key"],
                instruction=f"Check the reminder on {ticket}, then run `./tasks --shared remind {ticket} --clear`. Recheck Inbox.",
            )
        return result

    def present_typed_goal_run(connection, owner, run):
        result = {field: value for field, value in run.items() if field != "id"}
        project, _ = projects.identifier(run["ticket"])
        result.update(agent_guidance.goal_run_prompts(connection, project, run["action"], run.get("includes_advance")))
        if run["action"] == "review":
            goal = goal_outcomes.read(connection, run["goal_id"], owner)
            if goal is not None:
                result["review_progress"] = goal_outcomes.review_progress(connection, goal, owner, run["due_at"])
        return result

    def typed_goal_run_instruction(run):
        action = "complete-goal-run" if run.get("started_at") else "start-goal-run"
        assessment = f"{goals.GOAL_REVIEW_ASSESSMENT} " if run["action"] == "review" else ""
        advance = ("Advance the Goal as part of this Review and record that work in the same outcome. "
                   if run.get("includes_advance") else "")
        progress = f"{run['review_progress']['message']} " if run.get("review_progress") else ""
        command = f"./tasks --shared {action} --ticket {run['ticket']} {run['key']}"
        if run.get("started_at"):
            command += ' "OUTCOME"'
        instructions = [f"Use the signed {action} action with ticket {run['ticket']} and run {run['key']}. "
                        f"For this scheduled run, use `{command}`. {progress}{advance}{assessment}Record the outcome and recheck Inbox."]
        for field, label in (("goal_advance_prompt", "Goal Advance"), ("goal_review_prompt", "Goal Review")):
            if prompt := run.get(field):
                instructions.append(f"{label}\n{prompt['prompt']}")
        if follow_up := run.get("goal_follow_up_guidance"):
            instructions.append(follow_up)
        return "\n\n".join(instructions)

    def ranked_inbox_items(works, asks, goal_runs):
        items = [{
            "kind": "ask_recheck", "key": ask["ticket"], "title": "Due request recheck",
            **({"title": "Feedback recheck due", "recheck": ask} if ask["kind"] == "feedback" else {}),
            **({"title": ask["question"], "recheck": ask}
               if ask["kind"] in ("question_evidence", "decision_evidence") else {}),
            **({"title": "Unanswered request review", "recheck": ask}
               if ask["kind"] in request_reviews.KINDS else {}),
            **({"title": "Team Ask answered", "recheck": ask} if ask["kind"] == "team_answer" else {}),
            **({"title": "Goal decision answered", "recheck": ask} if ask["kind"] == "goal_answer" else {}),
            **({"title": "Watched PR conflict", "recheck": ask} if ask["kind"] == "conflict" else {}),
            **({"title": "Watched release update", "recheck": ask} if ask["kind"] == "release" else {}),
        } for ask in asks]
        for work in works:
            item = inbox_work_result(work)
            if run := item.get("goal_run"):
                item["goal_run"] = goal_runs[run["key"]]
            if "occurrence_key" in work:
                item["occurrence_key"] = work["occurrence_key"]
            items.append(item)
        return items

    def inbox_selection(connection, owner, project, *, wake_at=None, delivery=False, ordinary_only=False,
                        pickup_at=None, timed_asks=True, feedback_rechecks=True):
        pickup_at = pickup_at or wake_at or ledger.timestamp()
        return query(connection).inbox_selection(
            owner, project=project, today=pacific_day(pickup_at),
            wake_at=wake_at, delivery=delivery, ordinary_only=ordinary_only, pickup_at=pickup_at, timed_asks=timed_asks,
            feedback_rechecks=feedback_rechecks,
        )

    def next_action_after_write(owner, project):
        try:
            with tasks_storage.read(db()) as connection:
                work, ask = inbox_selection(connection, owner, project, wake_at=inbox_wake_instant())
                if ask:
                    return {"project": project, "kind": "ask_recheck", "ask_recheck": ask}
                if work and (run := work.get("goal_run")):
                    presented = present_typed_goal_run(connection, owner, run)
                    return {"project": project, "kind": "work",
                            "work": {**inbox_work_result(work), "goal_run": presented},
                            "instruction": typed_goal_run_instruction(presented)}
                if work and work["kind"] == "goal_timed":
                    return {"project": project, "kind": "work", "work": inbox_work_result(work)}
                if inbox_goals_lead(connection, owner, project, work) and (
                    occurrences := presented_goal_occurrences(connection, owner, project)
                ):
                    goal_context = goals.queue_context(connection, owner, project, principal=actor_key())
                    return {
                        "project": project, "kind": "goal_occurrences", "goal_occurrences": occurrences,
                        "instruction": goals.occurrence_guidance(goal_context, occurrences),
                    }
                if work:
                    return {"project": project, "kind": "work", "work": inbox_work_result(work),
                            **offered_goal_prompt(connection, work, [])}
                if standing := goals.queue_context(connection, owner, project, principal=actor_key())["standing_goals"]:
                    return {
                        "project": project, "kind": "standing_goal", "goal": standing[0],
                        **offered_goal_prompt(connection, None, standing),
                        "instruction": (goals.KEEP_EXPLORING if standing[0].get("keep_exploring")
                                        else agent_guidance["standing-exploration"]),
                    }
        except Exception:
            # This advisory read runs after the write commits and must preserve its receipt.
            app.logger.exception("Could not read next work after a successful task write.")
            return {"project": project, "kind": "unavailable"}
        return {"project": project, "kind": "empty"}

    def local_dri_action_limits():
        limits = {name: STANDING_RAFT_REQUIRED for name in sorted(STANDING_RAFT_ACTIONS)}
        if codex_snapshot_uploader is not None:
            limits[CODEX_SNAPSHOT_ACTION] = "Only the board's configured snapshot uploader can use this action."
        return limits

    def dispatch_action(name, data, *, answer_projection=None):
        if name == "api-usage-report" and api_usage:
            return request_usage_report(data)
        if name == "agent-usage-report":
            return agent_usage_report()
        write = request.method != "GET"
        timing = g.get("runtime_stage_timing") if runtime_stage_probe is not None else None
        if timing is None:
            actor = current_actor(write=write, required=True)
        else:
            with timing.measure("identity_profile"):
                actor = current_actor(write=write, required=True)
        if write:
            data = validate_advisory_reasons(data, actor)
        if name in ("ask-policy", "save-ask-policy"):
            return ask_settings(actor, data, write=write)
        if name == "reports-summary":
            return report_projection(data, actor, answer_projection, summary=True)
        if name == "shared-asks":
            return shared_ask_rows(data)
        if name == "team-asks":
            return team_ask_rows(data)
        if name == "stats-runtime-coverage":
            project = project_filter({"project": text(data, "project", maximum=8)})
            start, end = runtime_timeline_range(data)
            now = runtime_observations.utc(ledger.timestamp())
            with tasks_storage.read(db()) as connection:
                scoped = read_runtime_timeline(connection, project, start, end, now)
                all_projects = runtime_observations.all_projects(
                    connection, runtime_enrollments, project_roster or {},
                    principal=actor["ledger_key"], start=start, end=end, now=now,
                )
            return {"project": scoped, "all": all_projects}
        if name == "set-wait-review-policy":
            return wait_review_policy(actor, data)
        profile = g.get("local_dri")
        limits = local_dri_action_limits() if profile is not None else {}
        if name in limits:
            raise RequestError(limits[name], 403)
        if name in {"set-ticket-feedback", "submit-ticket-feedback"}:
            return feedback_action(actor, task_number(text(data, "id", maximum=32)), data,
                                   configure=name == "set-ticket-feedback")
        if name == "stats-delivery-latency":
            project = project_scope(data, use_default=False)
            start, end = runtime_timeline_range(data)
            start, end = (tasks_stats.utc_text(int(bound.timestamp())) for bound in (start, end))
            with tasks_storage.read(db()) as connection:
                result = read_stats_delivery_latency(connection, project, start, end)
            return {"project": project, "from": start, "to": end, **result}
        if name == "create-project":
            return create_shared_project(actor, data)
        if name == "set-project-icon":
            project = project_filter({"project": text(data, "project", maximum=8)})
            image = signed_image(data, "icon_base64")
            return {"receipt": f"{project} · Project icon saved", **save_project_icon(project, image)}
        if name in ("project-owners", "set-project-owner", "ring1-members", "set-ring1-member"):
            project = project_filter({"project": text(data, "project", maximum=8)})
            edit = name.startswith("set-")
            handler = change_project_owners if name in ("project-owners", "set-project-owner") else change_project_ring1
            result = handler(actor, project, data if edit else None)
            return {"receipt": f"{project} · Project access saved", **result} if edit else result
        if name in RESOURCE_ACTIONS:
            return resource_access(actor, text(data, "project", maximum=8), RESOURCE_ACTIONS[name], data, data.get("key"))
        if name == "dependency-edges":
            return dependency_edges(text(data, "project", maximum=8))
        if name == "hourly-alert-inventory":
            project = project_filter({"project": text(data, "project", maximum=8)})
            scope = text(data, "scope", maximum=12)
            reference = text(data, "ticket", optional=True, maximum=32)
            paging = page_args(data, default=100)
            if scope not in hourly_alerts.SCOPES:
                raise RequestError("Choose parked, waiting, or ready.")
            if reference and paging["before"] is not None:
                raise RequestError("Read one exact ticket or page the inventory.")
            with tasks_storage.read(db()) as connection:
                require_visible_project(connection, project)
                if g.get("personal_agent_api") or not projects.manages(connection, project, actor["ledger_key"]):
                    raise ProjectManagerOnly(
                        "Only this project's manager can read its hourly alert inventory.", "hourly-alert-inventory",
                    )
                if reference and not reference.startswith(f"{project}-"):
                    raise NotFound()
                ticket_id = task_number(reference) if reference else None
                now = datetime.fromisoformat(ledger.timestamp())
                return hourly_alerts.inventory(query(connection), project, scope, now, ticket_id=ticket_id, **paging)
        if name == "set-agent-prompt":
            guidance = data.get("guidance")
            if guidance is None:
                raise RequestError("Provide guidance. Send an empty string to restore inherited text.")
            project = project_filter({"project": text(data, "project", maximum=8)})
            prompt = text(data, "prompt", maximum=32)
            result = project_writing_guidance(
                actor, project, {"prompt": prompt, "guidance": None if guidance == "" else guidance}, write=True,
            )
            effective = result["prompts"][prompt]
            return {"project": project, "prompt": prompt, "effective": effective,
                    "receipt": f"{project} · {prompt} · Effective source: {effective['source']}"}
        prompt_manager_read = name in {"context", "field-guidance"} and manages_board_prompts(actor)
        reporting_admin = name in {"reporting-lines", "set-reporting-line"} and reporting_editor(actor, shared=True)
        if (name not in ("list-projects", "request-trace") and not reporting_admin and actor["kind"] != "agent"
                and not g.get("personal_agent_api") and not prompt_manager_read):
            raise RequestError("This action requires a signed-in agent or Personal Agents connection.", 403)
        if g.get("personal_agent_api") and name in STANDING_RAFT_ACTIONS:
            raise RequestError(STANDING_RAFT_REQUIRED, 403)
        if name in ("dri-postboard", "dri-postboard-history", "save-dri-postboard"):
            project = text(data, "project", maximum=8)
            if name != "save-dri-postboard":
                operation = "history" if name == "dri-postboard-history" else "read"
                return dri_postboard(actor, project, text(data, "dri", maximum=160), operation, data)
            try:
                sources = json.loads(data["source_ticket_ids"])
            except (TypeError, ValueError) as error:
                raise RequestError("Encode source_ticket_ids as a JSON array.") from error
            expected = data.get("expected_revision_id")
            fields = {**data, "source_ticket_ids": sources, "expected_revision_id": None if expected == "" else expected}
            saved = dri_postboard(actor, project, actor["ledger_key"], "append", fields)
            return {**saved, "receipt": f"Saved {saved['project']} postboard revision {saved['current']['revision_id']}."}
        if name in attachment_routes.ACTIONS:
            return invoke_attachment(name, data, actor)
        key = actor["ledger_key"]
        if name == "open-ready-wake":
            return open_ready_wake(actor, data)
        if demo_review_config is not None and name == demo_review.SIGNED_ACTION:
            if profile is not None or actor["kind"] != "agent" or key != demo_config.actor:
                raise RequestError("Use the configured signed demo comparison operator.", 403)
            project = project_filter({"project": demo_config.project})
            if ring1.private(db(), project):
                raise RequestError("Demo comparison routing requires a shared project.", 403)
            apply = str(data.get("apply", "false")).lower()
            if apply not in ("true", "false"):
                raise RequestError("Send apply as true or false.")
            try:
                observation = demo_review.json_object(text(data, "observation", maximum=demo_review.JSON_LIMIT))
                outcome = demo_review.apply_verified(db(), demo_config, observation, dry_run=apply == "false", explain=True)
            except PermissionError as error:
                raise RequestError(str(error), 403) from error
            except ValueError as error:
                raise RequestError(str(error), 400) from error
            return outcome if isinstance(outcome, dict) else {"outcome": outcome}
        if name == "list-projects":
            return project_directory(actor)
        if name == "context":
            context = {
                **cli_version_notice(release_source, data.get("cli_version")),
                "actor": actor_profile(actor), "board": base + "/",
                "action_manifest": base + ACTION_MANIFEST_PATH,
                "parking_protocol": ledger.PARKING_PROTOCOL_VERSION,
                "decision_recipient_lookup": True,
                "daily_inbox_refresh": True,
                "handoff_recipient_lookup": True,
                "timed_goal_cues": True,
                "goal_continuation_cues": True,
                "goal_occurrence_cues": True,
                "ask_recheck_cues": True,
                "timed_ask_rechecks": True,
                "feedback_rechecks": True,
                "inbox_wake_cues": profile is None and actor["kind"] == "agent" and not g.get("personal_agent_api"),
                "watcher_health_reports": True,
                "watcher_cue_pauses": True,
                "can_create_project": project_admin_access(db(), actor),
                "attachments_enabled": attachment_storage is not None,
                "default_project": profile["project"] if profile is not None else projects.default_project(db()),
            }
            if profile is not None:
                context["project"] = profile["project"]
                context["human_questions"] = profile["human_questions"]
                context["local_question_recipients"] = True
                context["explicit_question_recipients"] = True
                context["unavailable_actions"] = limits
            if actor["kind"] == "agent" and profile is None and actor["server_id"] == (raft_config or {}).get("server_id"):
                context["raft_agent_subject"] = actor["subject"]
            if agent_guidance.cli:
                context["cli_guidance"] = agent_guidance.cli
            if g.get("personal_agent_api"):
                context["personal_agent_access"] = g.personal_agent_api
            return context
        if name == "report-runtime-observation":
            project = project_filter(data)
            if (actor["kind"] != "agent" or g.get("personal_agent_api")
                    or actor["subject"] not in runtime_enrollments.get(project, ())):
                raise RequestError("Runtime reporting is not enabled for this signed agent and project.", 403)
            state = text(data, "state", maximum=11)
            raft_status = text(data, "raft_status", optional=True, maximum=64)
            now = runtime_observations.utc(ledger.timestamp())
            try:
                observed, run_id = runtime_observations.observation(
                    state, text(data, "observed_at", maximum=40), text(data, "run_id", maximum=36), now, raft_status,
                )
            except ValueError as error:
                raise RequestError(str(error)) from error
            transaction = tasks_storage.write(db())
            if timing is not None:
                transaction = runtime_stage_sample.measure_write(transaction, timing)
            with transaction as connection:
                require_visible_project(connection, project)
                roster = (project_roster or {}) if project == projects.DEFAULT else {}
                agents = runtime_observations.project_agents(connection, project, roster, principal=key)
                if not any(agent["ledger_key"] == key for agent in agents):
                    raise RequestError("Use an agent recorded in this project.", 403)
                if not runtime_observations.record(connection, project, key, observed, run_id, state, raft_status):
                    raise RequestError("That runtime observation slot already has a different result.", 409)
            return {"receipt": f"{project} · Runtime observation recorded"}
        if name == "report-watcher-health":
            if actor["kind"] != "agent" or g.get("personal_agent_api"):
                raise RequestError("Use the watcher's own signed Raft agent.", 403)
            project = project_filter(data, use_default=True)
            state = text(data, "state", maximum=8)
            revision = text(data, "revision", optional=True, maximum=40)
            stalled = str(data.get("stalled", "")).lower()
            goals_enabled = str(data.get("goals", "")).lower()
            if state not in ("running", "exited") or stalled not in ("true", "false") or goals_enabled not in ("true", "false"):
                raise RequestError("Provide the watcher state and enabled modes.")
            if revision is not None and re.fullmatch("[0-9a-f]{40}", revision) is None:
                raise RequestError("Use an exact Git revision or omit it.")
            with tasks_storage.write(db()) as connection:
                require_visible_project(connection, project)
                roster = (project_roster or {}) if project == projects.DEFAULT else {}
                agents = runtime_observations.project_agents(connection, project, roster, principal=key)
                if not any(agent["ledger_key"] == key for agent in agents):
                    raise RequestError("Use an agent recorded in this project.", 403)
                watcher_health.report(connection, project, key, revision, state, stalled == "true",
                                      goals_enabled == "true", ledger.timestamp())
            return {"receipt": f"{project} · Watcher status recorded"}
        if name in {"raft-channel-show", "raft-channel-set"}:
            return project_channel(actor, project_filter(data), data if write else None)
        if name == "project-self-diagnostics":
            return diagnostic_settings(project_filter(data))
        if name == "set-project-self-diagnostics":
            settings = data["settings"]
            if isinstance(settings, str):
                try:
                    settings = json.loads(settings)
                except ValueError as error:
                    raise RequestError("Encode diagnostics settings as a JSON object.") from error
            if not isinstance(settings, dict):
                raise RequestError("Supply diagnostics settings as a JSON object.")
            project = project_filter(data)
            return {**diagnostic_settings(project, settings), "receipt": f"{project} · Self-diagnostics saved"}
        if name == "reporting-lines":
            return read_reporting_lines(actor, data, shared=True)
        if name == "set-reporting-line":
            if "clear" in data:
                if data["clear"] != "true" or "reports_to" in data:
                    raise RequestError("Choose a person or clear the reporting line.")
                data = {**data, "reports_to": None}
            result = save_reporting_line(actor, data, shared=True)
            return {**result, "receipt": "Global reporting line saved"}
        if name == "project-watcher-config":
            return project_watcher_settings(project_filter(data))
        if name == "set-project-watcher-config":
            project = project_filter(data)
            expected_revision = data.get("expected_revision")
            if isinstance(expected_revision, str) and re.fullmatch(r"[0-9]{1,16}", expected_revision):
                expected_revision = int(expected_revision)
            settings = data.get("settings")
            if isinstance(settings, str):
                try:
                    settings = json.loads(settings)
                except ValueError as error:
                    raise RequestError("Encode watcher settings as a JSON object.") from error
            result = project_watcher_settings(project, write=True, data={
                "expected_revision": expected_revision, "settings": settings,
            })
            return {**result, "receipt": f"{project} · Watcher settings saved"}
        if name == "project-advanced-settings":
            return project_advanced_settings(project_filter(data))
        if name == "set-project-advanced-settings":
            project = project_filter(data)
            raw_revision = data.get("revision")
            if isinstance(raw_revision, str) and re.fullmatch(r"[0-9]{1,16}", raw_revision):
                raw_revision = int(raw_revision)
            settings = data.get("settings")
            if isinstance(settings, str):
                try:
                    settings = json.loads(settings)
                except ValueError as error:
                    raise RequestError("Encode Settings as a JSON object.") from error
            result = project_advanced_settings(project, {"revision": raw_revision, "settings": settings})
            return {**result, "receipt": f"{project} · Advanced settings saved"}
        if name == "project-extension-health":
            return read_project_extension_health(data)
        if name == "field-guidance":
            project = project_filter(data, use_default=True)
            result = writing_guidance(project, actor)
            effective = agent_guidance.inbox_follow_up(db(), project, key)
            result["prompts"][tasks_guidance.INBOX_FOLLOW_UP] = {
                "prompt": effective["prompt"], "source": effective["source"],
            }
            return result
        if name == "decision-delivery":
            if actor["kind"] != "agent":
                raise NotFound()
            number = task_number(data["id"])
            event = integer(data["request_id"], "request_id")
            with tasks_storage.read(db()) as connection:
                task = ledger.find_task(connection, number)
                if (task is None or task["state"] != "human_review" or task["event_id"] != event
                        or decision_sender(connection, task) != key):
                    raise NotFound()
                return decision_delivery(actor, task, task["waiting_on"])
        if name == "configure-ticket-fields":
            project = project_filter(data)
            try:
                fields = json.loads(text(data, "fields", maximum=12000))
            except ValueError as error:
                raise RequestError("Send the complete project field list as a JSON array.") from error
            return project_field_config(actor, project, write=True, fields=fields)
        if name in {"my-agent-delivery-choice", "confirm-agent-delivery-choice"}:
            return own_delivery_choice(name, actor, data, write=write)
        if name in {"my-wake-subscriptions", "set-wake-subscription"}:
            return agent_wake_subscriptions(actor, data, write=write)
        if name in {"my-cue-pauses", "set-cue-pause"}:
            return watcher_cue_pauses(key, data, write=write)
        if name == "acknowledge-stalled-cue":
            return acknowledge_stalled_cue(key, data)
        if name == "idle-goal-offer":
            return idle_goal_offer(key, data)
        if name == "my-ticket-cues":
            project = project_scope(data)
            limit = integer(data.get("limit", 20), "limit", maximum=20)
            with tasks_storage.read(db()) as connection:
                items = query().virtual_ticket_cues(key, project=project, now=ledger.timestamp(), limit=limit)
                for item in items:
                    if item["kind"] == "recovery":
                        scope, _ = projects.identifier(item["ticket"])
                        item["workflow_prompt"] = agent_guidance.workflow_prompt(
                            connection, scope, tasks_guidance.STALLED_FOLLOW_UP,
                        )
            return {"items": items}
        if name in {"my-requested-asks", "acknowledge-ask-recheck", "defer-ask-recheck", "review-request"}:
            raw = text(data, "cue_key", optional=not write, maximum=64)
            exact = None
            if raw is not None:
                cue = re.fullmatch(rf"(decision|attention|feedback|conflict|release|goal_answer|team_answer|question_evidence|decision_evidence|question_review|decision_review):([1-9][0-9]{{0,18}}):({INBOX_REMINDER_VALUE})", raw)
                if cue is None:
                    raise RequestError("Use the exact ask recheck key from the signed Inbox.")
                kind, identifier, reminder = cue.groups()
                field = "date" if len(reminder) == 10 else "at"
                exact = (kind, integer(identifier, "request ID"), inbox_reminder({field: reminder}))
            if write and (name == "review-request") != (exact[0] in request_reviews.KINDS):
                raise RequestError("Use review-request for a requester deadline and the ordinary actions for other cues.")
            # The sender's exact cue can refer to work outside their default Inbox project.
            project = None if name == "acknowledge-ask-recheck" else project_scope(data, use_default=exact is None)
            if not write:
                with tasks_storage.read(db()):
                    return {"items": query().requested_asks(
                        key, project=project, exact=exact, today=pacific_day(ledger.timestamp()),
                        answer_projection=answer_projection,
                    )}
            with tasks_storage.write(db()) as connection:
                at = ledger.timestamp()
                items = query(connection).requested_asks(key, project=project, exact=exact, today=pacific_day(at), now=at)
                if not items:
                    raise NotFound()
                if name == "review-request":
                    result = request_reviews.keep(connection, items[0], data, at)
                    ledger.bump_revision(connection, projects.identifier(items[0]["ticket"])[0])
                    return result
                seen = connection.execute(
                    "SELECT 1 FROM ask_recheck_acknowledgments WHERE requester = ? AND cue_key = ?", (key, raw),
                ).fetchone()
                if name == "defer-ask-recheck":
                    if "minutes" not in data:
                        connection.execute("DELETE FROM ask_recheck_deferrals WHERE requester = ? AND cue_key = ?",
                                           (key, raw))
                        return {"cue_key": raw, "deferred_until": None}
                    minutes = integer(data["minutes"], "minutes", maximum=999_999_999)
                    if seen is not None or items[0]["cue_key"] != raw:
                        raise RequestError("This ask recheck is no longer due.", 409)
                    until = tasks_recurring.utc_text(datetime.fromisoformat(at) + timedelta(minutes=minutes))
                    saved = connection.execute(
                        """INSERT INTO ask_recheck_deferrals VALUES (?, ?, ?)
                           ON CONFLICT (requester, cue_key) DO UPDATE SET deferred_until =
                               CASE WHEN ask_recheck_deferrals.deferred_until <= ? THEN excluded.deferred_until
                                    ELSE ask_recheck_deferrals.deferred_until END
                           RETURNING deferred_until""", (key, raw, until, at),
                    ).fetchone()
                    return {"cue_key": raw, "deferred_until": saved["deferred_until"]}
                if seen is None:
                    if items[0]["cue_key"] != raw:
                        raise RequestError("This ask recheck is no longer due.", 409)
                    connection.execute(
                        "INSERT INTO ask_recheck_acknowledgments VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                        (key, raw, at),
                    )
                    connection.execute("DELETE FROM ask_recheck_deferrals WHERE requester = ? AND cue_key = ?",
                                       (key, raw))
            return {"cue_key": raw, "acknowledged": True}
        if name == "my-notification-plan":
            if not native_signed_work(name, actor):
                raise RequestError("Use the recipient's signed Raft session to read a notification plan.", 403)
            project = project_filter({"project": text(data, "project", maximum=8)})
            cue_key = text(data, "cue_key", optional=True, maximum=256)
            with tasks_storage.read(db()) as connection:
                require_visible_project(connection, project)
                plan = notification_plan.read_plan(connection, base, key, project, at=ledger.timestamp(),
                                                   guidance=agent_guidance, cue_key=cue_key)
            return {"version": 1, "plan": plan}
        if name == "my-inbox-wake":
            timed_asks = data.get("timed_ask_rechecks") == "true"
            feedback_rechecks = data.get("feedback_rechecks") == "true"
            project = project_scope(data)
            wake_at = ledger.timestamp()
            include_occurrences = data.get("include_occurrences") == "true"
            with tasks_storage.read(db()) as connection:
                stalled = query(connection).stalled_wake_context(key, project=project, wake_at=wake_at)
                context = {"stalled_context": stalled} if stalled else {}
                if include_occurrences:
                    occurrences = query(connection).inbox_wake_occurrences(
                        key, project=project, wake_at=wake_at, timed_asks=timed_asks,
                        feedback_rechecks=feedback_rechecks,
                    )
                    return {**occurrences, **context}
                work, ask = inbox_selection(connection, key, project, wake_at=wake_at, delivery=True, timed_asks=timed_asks,
                                            feedback_rechecks=feedback_rechecks)
                if ask:
                    return {**context, "ask_recheck": ask}
                if work:
                    kind = work["kind"]
                    if run := work.get("goal_run"):
                        return {**context, "goal_project": projects.identifier(work["key"])[0],
                                "goal_ticket": work["key"], "goal_run": run}
                    goal_kind = ledger.task_goal_kind(connection, work["id"]) if kind in ("in_progress", "reminder") else None
                    if (kind in ("goal_review", "goal_timed") or (kind == "reminder" and goal_kind)
                            or (goal_kind == "standing" and goals.active_exploration_criterion(connection, work["id"]))):
                        return {**context, "goal_project": projects.identifier(work["key"])[0], "goal_ticket": work["key"]}
                    if goal_kind:
                        work["goal"] = True
                    return {**context, "work": work}
                standing = goals.queue_context(connection, key, project, principal=actor_key())["standing_goals"]
                if standing:
                    return {**context, "goal_project": standing[0]["project"], "goal_ticket": standing[0]["ticket"]}
                return {**context, "goal_project": project or projects.default_project(connection)}
        if name == "my-next":
            timed_asks = data.get("timed_ask_rechecks") == "true"
            feedback_rechecks = data.get("feedback_rechecks") == "true"
            project = project_scope(data)
            with tasks_storage.read(db()) as connection:
                wake_at = inbox_wake_instant()
                pickup_at = wake_at or ledger.timestamp()
                delivery = wake_at is not None and data.get("for_wake") == "true"
                board = query(connection)
                work, ask, ranking = board.inbox_selection_with_ranking(
                    key, project=project, today=pacific_day(pickup_at), wake_at=wake_at, delivery=delivery,
                    pickup_at=pickup_at, timed_asks=timed_asks, feedback_rechecks=feedback_rechecks,
                )
                result = {"work": inbox_work_result(work), **goals.queue_context(connection, key, project, principal=actor_key())}
                goal_runs = {}
                if not delivery:
                    works, asks = ranking or board.mixed_inbox_work(
                        key, project=project, wake_at=wake_at, pickup_at=pickup_at, timed_asks=timed_asks,
                        feedback_rechecks=feedback_rechecks,
                    )
                    goal_runs = {
                        run["key"]: present_typed_goal_run(connection, key, run)
                        for item in works if (run := item.get("goal_run"))
                    }
                    result["ranked_items"] = ranked_inbox_items(works, asks, goal_runs)
                    if goal_runs:
                        result["goal_runs"] = list(goal_runs.values())
                if ask:
                    if ask["kind"] in request_reviews.KINDS:
                        return {**result, "ask_recheck": ask, "next_step": (
                            "Check current Activity and related work. Use review-request with evidence and a new "
                            "deadline to keep the request, correct it, or withdraw it with evidence if authorized. "
                            "Silence never grants approval."
                        )}
                    instruction = "Open the due ask and check its current outcome."
                    if ask["kind"] == "team_answer":
                        instruction = "Open the Team answer and check what can proceed."
                    if ask["kind"] == "goal_answer":
                        instruction = "Open the Goal decision answer and check what can proceed."
                    if ask["kind"] == "feedback":
                        instruction = "Open the exact feedback and decide what needs follow-up."
                    if ask["kind"] == "release":
                        instruction = "Check the release evidence. Eligibility alone does not confirm deployment."
                    if ask["kind"] == "conflict":
                        instruction = "Check the linked PR and coordinate the conflict with its owner."
                    return {
                        **result,
                        "ask_recheck": ask,
                        "next_step": (
                            f"{instruction} "
                            "Record the outcome or blocker, acknowledge the recheck with its cue key, and recheck Inbox."
                        ),
                    }
                typed_run = work.get("goal_run") if work else None
                if not typed_run and inbox_goals_lead(connection, key, project, work) and (
                    items := presented_goal_occurrences(connection, key, project)
                ):
                    result["goal_occurrences"] = items
                    result["goal_occurrence_guidance"] = goals.occurrence_guidance(result, items)
                result["inbox_follow_up"] = inbox_follow_up(connection, project, work, result["standing_goals"], key)
                result.update(offered_goal_prompt(connection, work, result["standing_goals"]))
                if not typed_run and (candidates := query().wait_review_candidates(key, project)):
                    result["wait_review"] = [{
                        **candidate,
                        "workflow_prompt": agent_guidance.workflow_prompt(
                            connection, projects.identifier(candidate["key"])[0], tasks_guidance.UNBLOCK_REVIEW,
                        ),
                    } for candidate in candidates]
                result.update(offered_work_prompt(connection, work))
                if work and work["kind"] in ("wait-review", "resolved-wait", "worker_checkpoint"):
                    kind = work["kind"]
                    ticket = work["key"]
                    event = work["source_event"]
                    if kind == "wait-review":
                        if "due_at" in work:
                            result["next_step"] = f"Open {ticket} and review what still blocks it."
                            if work["may_resume"]:
                                result["next_step"] += (
                                    f' If work can proceed, run `./tasks --shared resume {ticket} '
                                    f'"<what you can do now>" --review-wait {event}`.'
                                )
                        elif work["may_resume"]:
                            result["next_step"] = (
                                f'Open {ticket} and record an actionable step with `./tasks --shared resume {ticket} '
                                f'"<what you can do now>" --review-wait {event}`, '
                                'or record the exact event that clears the wait.'
                            )
                        else:
                            result["next_step"] = f"Open {ticket} and check the linked parked prerequisite."
                        result["next_step"] += (
                            f' If the wait stays open, use `./tasks --shared log {ticket} "<why it still waits>" '
                            f'--checkpoint --wait-review-key {work["wake_key"]}`.'
                        )
                    elif kind == "resolved-wait":
                        result["next_step"] = (
                            f'{work["blocker_ticket"]} finished. Confirm it with `./tasks --shared confirm-blocker '
                            f'{ticket} {event} "<verified outcome>" --blocker-event {work["blocker_event"]}`.'
                        )
                    else:
                        result["next_step"] = f"Open worker run W-{work['worker_run']} on {ticket} and record its outcome or blocker."
                if prompt := result.get("workflow_prompt"):
                    if prompt["key"] == tasks_guidance.READY_PICKUP:
                        result["next_step"] = f"{agent_guidance.next_step(name, data, result)} {prompt['prompt']}"
                    elif prompt["key"] == tasks_guidance.UNBLOCK_REVIEW:
                        result["next_step"] = f"{result['next_step']} {prompt['prompt']}"
                    else:
                        result["next_step"] = prompt["prompt"]
                if typed_run:
                    typed_run = goal_runs.get(typed_run["key"]) or present_typed_goal_run(connection, key, typed_run)
                    result["work"]["goal_run"] = typed_run
                    result["next_step"] = typed_goal_run_instruction(typed_run)
                elif work and work["kind"] == "goal_timed":
                    result["next_step"] = result["work"]["instruction"]
                    if instruction := result.get("goal_occurrence_guidance"):
                        result["next_step"] += f" {instruction}"
            return {**result, "inbox_refresh": daily_inbox_refresh(actor, data)}
        if name == "my-goals":
            project = project_filter(data, use_default=True)
            with tasks_storage.read(db()) as connection:
                standing = goals.standing(connection, key, project, include_ticket=True)
                result = {"goal": goals.get(connection, project, key),
                          "milestones": goals.milestones(connection, project, key, include_ticket=True),
                          "standing_goal": next(iter(standing), None), "standing_goals": standing}
                now = datetime.fromisoformat(ledger.timestamp()).astimezone(PACIFIC)
                if schedules := goal_cadence.schedules(connection, key, project, now):
                    result["review_schedules"] = schedules
                    times = {ticket: schedule["review_time"] for ticket, schedule in schedules.items()
                             if schedule["state"] == "active" and schedule.get("review_time")}
                    if times:
                        result["review_times"] = times
                return result
        if name == "my-goal-occurrences":
            project = project_scope(data)
            with tasks_storage.read(db()) as connection:
                return {"items": presented_goal_occurrences(connection, key, project)}
        if name == "complete-goal-occurrence":
            return complete_goal_occurrence(key, task_number(data["id"]), data)
        if name in ("save-relationship", "remove-relationship"):
            remove = name == "remove-relationship"
            if ("id" in data) == ("goal_id" in data):
                raise RequestError("Provide exactly one ticket id or goal_id.")
            if "goal_id" in data:
                return save_relationship(actor, data, goal_id=text(data, "goal_id", maximum=64), remove=remove)
            return save_relationship(actor, data, number=task_number(data["id"]), remove=remove)
        if name == "goal-outcome":
            ticket, goal_id = ticket_or_legacy_reference(data, "goal_id")
            return show_outcome_goal(key, goal_id, ticket=ticket, answer_projection=answer_projection)
        if name == "transfer-goal-owner":
            ticket, goal_id = ticket_or_legacy_reference(data, "goal_id")
            return transfer_outcome_owner(actor, goal_id, data, ticket=ticket)
        if name == "goal-reviews":
            ticket, goal_id = ticket_or_legacy_reference(data, "goal_id")
            return show_outcome_goal_reviews(key, goal_id, data, ticket=ticket)
        if name == "change-ticket-goal":
            return change_ticket_goal(key, text(data, "ticket", maximum=80), data)
        if name == "save-goal-assessment":
            return save_goal_assessment(key, data)
        if name == "change-goal-work":
            ticket, goal_id = ticket_or_legacy_reference(data, "goal_id", ticket_field="goal_ticket")
            return change_outcome_work(key, goal_id, data, goal_ticket=ticket)
        if name in ("start-goal-run", "complete-goal-run"):
            ticket, goal_id = ticket_or_legacy_reference(data, "goal_id")
            return write_outcome_run(key, goal_id, name.removesuffix("-goal-run"), data, ticket=ticket)
        if name == "save-goal-work-setup":
            ticket, goal_id = ticket_or_legacy_reference(data, "goal_id")
            setup = {field: data[field] for field in goal_work_setup.FIELDS if field in data}
            for field in ("review", "advance_schedule"):
                if isinstance(setup.get(field), str):
                    try:
                        setup[field] = json.loads(setup[field])
                    except ValueError as error:
                        raise RequestError(f"Provide {field} as JSON.") from error
            return save_goal_work_setup(key, goal_id, setup, ticket=ticket)
        if name == "handoff-review-clock":
            return handoff_review_clock(key, data)
        if name == "save-goal-schedule":
            ticket, goal_id = ticket_or_legacy_reference(data, "goal_id")
            return save_outcome_schedule(
                key, goal_id, text(data, "schedule_id", optional=True, maximum=80), data, signed=True, ticket=ticket,
            )
        if name == "request-goal-final-decision":
            ticket, goal_id = ticket_or_legacy_reference(data, "goal_id")
            return propose_goal_final_report(actor, goal_id, data, ticket=ticket)
        if name == "set-goal-exploration":
            number = task_number(data["id"])
            mode, criterion = dated_exploration(data)
            if mode is None:
                raise RequestError("Send keep_exploring as true or false.")
            with tasks_storage.write(db()) as connection:
                task = ledger.find_task(connection, number)
                if task is None or task["dri"] != key:
                    raise NotFound()
                project = require_visible_task(connection, number)
                if task["state"] in ("done", "closed") or ledger.task_goal_kind(connection, number) not in {"original", "milestone"}:
                    raise RequestError("Choose an active dated goal.", 409)
                if set_dated_exploration(connection, number, criterion):
                    ledger.bump_revision(connection, project)
            ticket = projects.row_reference(task)
            receipt = f"{ticket} · {'Keep exploring' if mode else 'One pass per day'}"
            return {"receipt": receipt, "ticket": ticket, "keep_exploring": mode, "stopping_criterion": criterion}
        if name == "my-goal-cues":
            project = project_filter(data, use_default=True)
            instant = ledger.timestamp()
            now = datetime.fromisoformat(instant).astimezone(PACIFIC)
            include_occurrences = str(data.get("include_occurrences", "")).lower() == "true"
            with tasks_storage.read(db()) as connection:
                work_project = project if profile is not None else None
                day = now.date().isoformat()
                wake_at = instant if data.get("for_wake") == "true" else None
                if include_occurrences:
                    work, ask = inbox_selection(
                        connection, key, work_project, wake_at=wake_at, delivery=wake_at is not None,
                        ordinary_only=True,
                    )
                    busy = ordinary = bool(work or ask)
                else:
                    busy, ordinary = goal_queue_state(connection, key, work_project, day, wake_at=wake_at)
                result = goal_cadence.candidates(connection, key, project, now, busy=busy,
                                                 ordinary_busy=ordinary,
                                                 include_timed=str(data.get("include_timed", "")).lower() == "true")
                paused = {projects.row_reference(row) for row in
                          cue_pauses.active(connection, key, instant, "goal")}
                result["cues"] = [cue for cue in result["cues"] if cue["ticket"] not in paused]
                if include_occurrences:
                    result["occurrences"] = [] if ordinary else [
                        item for item in goal_cadence.occurrences(connection, key, project, now)
                        if item["ticket"] not in paused
                    ]
                if result["standing"] and result["standing"]["ticket"] in paused:
                    result["standing"] = None
                if result["standing"] or result["cues"]:
                    result["goal_review_prompt"] = agent_guidance.project_prompt(connection, project, tasks_guidance.GOAL_REVIEW)
                return result
        if name == "set-goal-review-time":
            saved = save_goal_schedule(key, task_number(data.get("id")), None, data.get("time"))
            return {**saved, "receipt": f"{saved['ticket']} · Goal review time {'saved' if saved['review_time'] else 'cleared'}"}
        if name == "save-goal":
            project = project_filter(data, use_default=True)
            kind = text(data, "kind", maximum=10)
            if kind not in ("standing", "dated", "legacy"):
                raise RequestError("Choose standing, dated, or legacy.")
            initial_advance = text(data, "initial_advance", optional=True, maximum=11)
            if initial_advance not in (None, "with_review", "review_only"):
                raise RequestError("Choose with_review or review_only for initial_advance.")
            previous = text(data, "milestone", optional=True, maximum=200)
            if kind != "dated" and previous is not None:
                raise RequestError("A milestone name applies only to a dated goal.")
            if kind == "standing" and ("deadline" in data or "tickets" in data):
                raise RequestError("A standing goal does not take a deadline or linked tickets.")
            if kind != "standing" and ("keep_exploring" in data or "stopping_criterion" in data):
                raise RequestError("Keep exploring applies to a standing goal.")
            if kind != "standing" and ("create" in data or "ticket" in data):
                raise RequestError("Explicit creation and the exact Goal ticket apply to standing goals.")
            summary = data.get("summary")
            if summary == "" and ("deadline" in data or "tickets" in data):
                raise RequestError("Clear a goal without sending deadline or ticket fields.")
            if kind == "standing":
                saved, feedback = save_standing_goal(
                    project, key, None if summary == "" else summary, data, include_ticket=True,
                    initial_advance=initial_advance,
                )
            else:
                value = None
                if summary != "":
                    value = {"summary": summary, "deadline": data.get("deadline"),
                             "tickets": array_arg(data, "tickets", maximum=50)}
                saved, feedback = save_dated_goal(
                    project, key, value, named=kind == "dated", previous=previous, allow_exact_retry=True,
                    include_ticket=True, initial_advance=initial_advance,
                )
            if saved:
                ticket = saved["ticket"]
                result = {"ticket": ticket, "receipt": f"{ticket} · {kind.capitalize()} goal saved",
                          "next_step": goal_work_setup.SETUP_PROMPT, **feedback}
                if not feedback and initial_advance is None:
                    result["feedback"] = action_feedback(
                        "warning", "GOAL_ADVANCE_SETUP_GUIDANCE",
                        "Schedule Review only or Advance and Review for the Goal owner.", field="advance_mode",
                    )
                return result
            return {"receipt": f"{project} · {kind.capitalize()} goal cleared"}
        if name == "my-queue":
            state = status_arg(data)
            return query().tasks(
                dri=key, state=state, project=project_scope(data), answer_projection=answer_projection,
                waiting_selector=text(data, "waiting_on", optional=True, strip=False),
                **queue_page_args(data, state, ready_order_at=ledger.timestamp()),
            )
        if name in ("unassigned-tasks", "board-tasks"):
            state = status_arg(data)
            owner = "" if name == "unassigned-tasks" else text(data, "dri", optional=True, maximum=160)
            return query().tasks(
                dri=owner, state=state, project=project_scope(data), answer_projection=answer_projection,
                waiting_selector=text(data, "waiting_on", optional=True, strip=False),
                **queue_page_args(data, state),
            )
        if name == "my-task-reminders":
            return own_task_reminders(key, data)
        if name == "my-reviews":
            with tasks_storage.read(db()) as connection:
                result = query().actionable_reviews(key, project=project_filter(data), **page_args(data))
                for item in result["items"]:
                    scope, _ = projects.identifier(item["task_key"])
                    item["workflow_prompt"] = agent_guidance.workflow_prompt(
                        connection, scope, tasks_guidance.REVIEW_HANDOFF,
                    )
            return result
        if name == "my-wake-workers":
            status = text(data, "status", maximum=10)
            if status not in ("planned", "running", "checkpoint"):
                raise RequestError("Choose planned, running, or checkpoint.")
            return query().wake_workers(key, status, **page_args(data))
        if name in ("worker-check", "worker-check-show"):
            return worker_check(actor, data, write=write)
        if name == "resolve-ticket-ask":
            return resolve_ticket_ask(actor, task_number(data["id"]), integer(data["request_id"], "request_id"), data)
        if name == "resolve-ticket-question":
            return resolve_ticket_question(actor, task_number(data["id"]), data)
        if name == "task":
            number = task_number(data.get("id"))
            prompt_enabled = progress_prompt_interval and actor["kind"] == "agent"
            external = g.get("external_agent")
            with tasks_storage.read(db()) if prompt_enabled or external else nullcontext():
                review = None
                if external:
                    owned = ledger.find_task(db(), number)
                    if owned is None or ledger.is_knowledge(owned):
                        raise NotFound()
                    if external_agents.REVIEW_ACTION in external["actions"].split(","):
                        review = external_review(db(), key, external["project"], task_id=number)
                    if owned["dri"] != key and review is None:
                        raise NotFound()
                result = detail(number, actor, answer_projection=answer_projection)
                if review is not None:
                    result["external_review"] = {field: review[field] for field in ("run", "brief", "status")}
                task = result["task"]
                if api_usage and task["record_kind"] == "knowledge":
                    g.usage_lookup = "knowledge-open"
                if (prompt_enabled and task["dri"] == key and task["state"] == "in_progress"
                        and not (task["waiting_on"] or task.get("blockers"))
                        and (activity := task["reported_progress"])):
                    elapsed = tasks_recurring.utc(ledger.timestamp()) - tasks_recurring.utc(activity["at"])
                    intervals = elapsed // progress_prompt_interval
                    if intervals >= 1:
                        result["progress_prompt"] = {
                            "interval_id": f"{task['key']}:{activity['id']}:{intervals}",
                            "message": (
                                "Share a brief update on progress, any blocker, and the next step. "
                                f'Run `./tasks --shared update {task["key"]} "<progress>"`.'
                            ),
                        }
            if task["dri"] == key and (ask := task.get("peer_request")) and not ask["review_run_id"]:
                reference = task["key"]
                if ask["phase"] == "acknowledgment" and ask["requester"] == key:
                    result["peer_request_next"] = (
                        f'Read the result, then run `./tasks --shared peer-ask acknowledge {reference} "<what you applied>"`.'
                    )
                elif (task["state"] in ("ready", "in_progress") and ask["phase"] in ("asked", "in_progress")
                      and peer_asks.pending_stamp_review(db(), task["id"])):
                    result["peer_request_next"] = "Record the verdict in Stamp for the pinned revision."
                elif ask["phase"] == "in_progress" and task["state"] == "in_progress":
                    result_command = f'./tasks --shared peer-ask result {reference} "<verified result>"'
                    if pin := peer_asks.pending_manual_review(db(), task["id"]):
                        repo, number = pin["pull"].split("#")
                        result_command += (
                            f' --manual-review https://github.com/{repo}/pull/{number} {pin["head"]} {pin["base"]}'
                            ' --link "Review evidence" "<URL>"'
                        )
                    result["peer_request_next"] = f"When the check is complete, run `{result_command}`."
            return result
        if name == "confirm-blocker":
            return confirm_blocker(
                actor, task_number(data.get("id")), integer(data.get("wait_event"), "wait_event"),
                writing_text(data, "note"), one_link(data), transition_force_reason(data),
                blocker_event=integer(data["blocker_event"], "blocker_event") if "blocker_event" in data else None,
            )
        if name == "task-activity":
            number = task_number(data.get("id"))
            activity = query().ticket_activity(number, key, answer_projection=answer_projection, **page_args(data))
            recorded = merges.recorded_merges(db(), number, [event["id"] for event in activity["items"]])
            for event in activity["items"]:
                if event["id"] in recorded:
                    event["recorded_merge_commit"] = recorded[event["id"]]
            return activity
        if name == "my-readiness":
            project = project_scope(data, use_default=False)
            with tasks_storage.read(db()):
                return query().readiness(key, project=project, **page_args(data))
        if name == "tagged-tasks":
            text(data, "project", maximum=8)
            tag = tag_filter(data, optional=False)
            if api_usage and tag == knowledge_records.DECISION_TAG:
                g.usage_lookup = "decision-lookup"
            return query().tasks(
                project=project_filter(data), tag=tag, include_knowledge=tag == knowledge_records.DECISION_TAG,
                answer_projection=answer_projection, **page_args(data),
            )
        if name == "search-results":
            return typed_search(data, answer_projection)
        if name == "search-result":
            return typed_search_detail(actor, text(data, "ref", maximum=32), answer_projection)
        if name == "suggest-duplicates":
            project = project_filter(data, use_default=True)
            title = text(data, "title", maximum=160)
            return {"items": query().task_suggestions(title, project=project, duplicates=True)}
        if name == "search-tasks":
            project = project_filter(data)
            result = query().tasks(
                project=project, include_knowledge=True, answer_projection=answer_projection, disclose_answers=False,
                **shared_ticket_search(data), **page_args(data),
            )
            return {
                "items": [
                    {
                        "id": task["id"], "key": task["key"], "title": task["title"],
                        "state": task.get("display_state", task["state"]),
                        **({"record_kind": "knowledge"} if ledger.is_knowledge(task) else {}),
                    }
                    for task in result["items"]
                ],
                "next_cursor": result["next_cursor"],
            }
        if name == "search-activity":
            return query().search_activity(
                text(data, "q", maximum=160, strip=False), project=project_filter(data),
                answer_projection=answer_projection, **page_args(data),
            )
        if name == "search-with-decisions":
            return query().search_with_decisions(
                project=profile["project"] if profile is not None else None, answer_projection=answer_projection,
                **shared_ticket_search(data), **page_args(data),
            )
        if name == "knowledge-areas":
            return knowledge_directory(project_filter(data), tree=data.get("tree") == "true")
        if name == "pull-brain":
            entry = text(data, "id", optional=True, maximum=28)
            return query().pull_brain(project_filter(data), task_number(entry) if entry else None)
        if name == "knowledge-sweep":
            return knowledge_page(actor, data, active_only=True)
        if name == "knowledge-archive":
            return set_knowledge_archive(actor, data["id"], data)
        if name == "knowledge-assign":
            return assign_knowledge_dri(actor, data["id"], text(data, "dri", optional=True, maximum=160))
        if name == "create-knowledge":
            return create_knowledge(actor, data)
        if name == "knowledge-stage":
            return stage_knowledge(actor, data.get("source"), data.get("id"), data)
        if name in ("knowledge-stage-review", "knowledge-stage-acknowledge", "knowledge-stage-reconcile",
                    "knowledge-stage-withdraw"):
            return review_knowledge_stage(actor, data, name)
        if name == "knowledge-place":
            index = text(data, "index", optional=True, maximum=5)
            if index not in (None, "true", "false"):
                raise RequestError("Use true or false for index.", 409)
            return place_knowledge(actor, data["id"], text(data, "area", maximum=240), index=index == "true")
        if name == "knowledge-reconcile":
            return reconcile_knowledge(actor, data)
        if name == "task-tag":
            return change_tag(actor, task_number(data.get("id")), data)
        if name == "assignees":
            return assignees(data, requester=actor)
        if name == "my-watches":
            return query().events(
                watcher=key, project=project_scope(data), answer_projection=answer_projection, **page_args(data),
            )
        if name == "my-activity":
            return query().related_activity(
                key, project=project_scope(data), answer_projection=answer_projection, **page_args(data),
            )
        if name == "create-task":
            return create_owned_ticket(actor, data)
        if name == "move-task":
            return move_ticket(actor, data["id"], data)
        if name in (maintenance.READ, maintenance.WRITE):
            text(data, "project", maximum=8)
            project = project_filter(data)
            if name == maintenance.READ:
                try:
                    with tasks_storage.read(db()) as connection:
                        project, schedule = maintenance.managed_schedule(connection, project, key)
                        return maintenance.describe(schedule, project)
                except PermissionError as error:
                    raise RequestError(str(error), 403) from error
            return change_maintenance(actor, data, project, encoded_members=True)
        if name == "recurring-add":
            return mutate(
                "recurring-add", actor, data, dri=key, key=text(data, "key", maximum=160),
                title=writing_text(data, "title"), step=writing_text(data, "step"),
                cadence_hours=integer(data.get("cadence_hours"), "Cadence hours"),
                next_at=text(data, "next_at", maximum=40),
                project=project_filter(data, use_default=True), explicit_project="project" in data,
            )
        if name == "recurring-tick":
            text(data, "project", maximum=8)
            project = project_filter(data)
            result = mutate("recurring-tick", actor, data, project=project, runtime_enrollments=runtime_enrollments)
            return {"receipt": f"{project} · Recurring work checked", **json.loads(result["receipt"])}
        if name == "ticket-recurrence":
            return change_ticket_recurrence(actor, task_number(data.get("id")), data)
        if name == "recurring-state":
            identifier, ticket = recurring_write_reference(data)
            return change_recurring(actor, data, identifier, ticket=ticket)
        if name == "complete-recurring-review":
            identifier, ticket = recurring_write_reference(data)
            return complete_recurring(actor, identifier, data, ticket=ticket)
        if name == "my-recurring-schedules":
            project = project_scope(data)
            with tasks_storage.read(db()) as connection:
                return query(connection).owned_recurring_schedules(project, key, **page_args(data))
        if name == "recurring-show":
            ticket, legacy = ticket_or_legacy_reference(data, "id")
            try:
                with tasks_storage.read(db()) as connection:
                    if ticket is None:
                        number = record_id(legacy, "R-", "Recurring ID")
                    else:
                        number = query(connection).recurring_number_for_ticket(task_number(ticket), key)
                        if number is None:
                            raise NotFound()
                    project = require_visible_schedule(number)
                    result = tasks_recurring.report(connection, number, key, ledger.timestamp(),
                                                    viewer=key, project=project,
                                                    task_scope=query().project_visibility("ticket.project_prefix"))
                    preview = query().recurrence_adoption(number, key)
                    return {**result, "project": project, **({"adoption": preview} if preview is not None else {})}
            except RequestError:
                raise
            except ValueError as error:
                raise RequestError(str(error), 404) from error
        if name == "set-profile":
            image = signed_image(data, "photo_base64", optional=True)
            return edit_profile(actor, role=data.get("role"), short_role=data.get("short_role"),
                                description=data.get("description"), avatar=image)
        if name == "worker-handoff":
            transition = text(data, "transition", maximum=30)
            if transition not in WORKER_TRANSITIONS:
                raise RequestError("Choose start, report, collect, or stop.")
            run = record_id(data.get("run"), "W-", "run ID")
            subagent = str(data.get("subagent", "false")).lower()
            if subagent not in ("true", "false"):
                raise RequestError("subagent must be true or false.")
            if subagent == "true" and (transition != "start" or actor["kind"] != "agent"):
                raise RequestError("Only a signed agent can mark its worker start as a subagent.")
            runtime_fields = {
                name: text(data, name, optional=True, maximum=maximum)
                for name, maximum in ledger.WORKER_RUNTIME_FIELDS.items() if name in data
            }
            return mutate(
                f"worker-{transition}", actor, data, run=run, subagent=subagent == "true",
                note=writing_text(data, "note", optional=transition == "start"),
                handle=text(data, "handle", optional=transition != "start", maximum=200),
                result=text(data, "result", optional=transition != "report", maximum=30),
                **runtime_fields,
            )
        number = task_number(data.get("id"))
        if name == peer_asks.COMMAND:
            return change_peer_ask(actor, data, number)
        if name == "change-ownership":
            return change_ownership(actor, number, data)
        if name == "close-task":
            return close_ticket(actor, number, data)
        if name == "edit-task-details":
            return edit_ticket(actor, number, data)
        if name == "set-ticket-field":
            return set_ticket_field(actor, number, data)
        if name == rollouts.ACTION:
            return set_rollout_status(actor, number, data)
        if name == "edit-checklist":
            return edit_ticket_checklist(actor, number, data)
        if name == "ask-capacity":
            return preview_ask(actor, number, data)
        if name == "adjust-ask":
            return adjust_ask(actor, number, data)
        if name == "raise-attention":
            value = data.pop("check_evidence", False)
            if not (value is True or value is False or value in ("true", "false")):
                raise RequestError("check_evidence must be true or false.")
            check_evidence = value is True or value == "true"
            audience = data.pop("audience", "person")
            if audience == "team":
                intent = data.pop("intent", "ask")
                if intent != "ask":
                    raise RequestError("Choose Team Ask or Team Question. FYI requires a Person recipient.")
                fields = {key: value for key, value in data.items() if key != "id"}
                kind = "attention" if "options" in fields else "ask"
                receipt = raise_team_ask(actor, number, kind, fields)
                if check_evidence:
                    receipt["evidence_advisory"] = "Team requests have no evidence link. Add supporting links to the ticket if needed."
                return receipt
            if audience != "person":
                raise RequestError("Choose Person or Team for the request audience.")
            return raise_attention(actor, number, data, check_evidence=check_evidence)
        if name == "my-sent-requests":
            return sent_attention_rows(actor, number, data, answer_projection)
        if name == "acknowledge-sent-response":
            return acknowledge_sent_response(actor, number, data)
        if name in {"edit-fyi", "fyi-revisions"}:
            request_id = integer(data.get("request_id"), "request ID")
            if name == "edit-fyi":
                return edit_fyi(actor, number, request_id, data)
            return fyi_history(actor, number, request_id, data)
        if name == "request-trace":
            identifier = integer(data.get("request_id"), "request_id")
            connection = db()
            project = require_visible_task(connection, number)
            participant = actor["ledger_key"]
            row = connection.execute(
                "SELECT unblocks_task_id FROM attention_requests WHERE id = ? AND task_id = ? "
                "AND intent = 'ask' AND recipient IS NOT NULL AND (sender = ? OR recipient = ?)",
                (identifier, number, participant, participant),
            ).fetchone()
            if row is None or project not in app.config.get("REQUEST_TRACE", {}):
                raise NotFound()
            if row["unblocks_task_id"]:
                require_visible_task(connection, row["unblocks_task_id"])
            items = request_trace.trace(connection, project, identifier)
            for item in items:
                for _, url in item.get("links", []):
                    if related := internal_link_project(connection, url):
                        require_visible_project(connection, related)
            return {"items": items}
        if name == "cancel-attention":
            request_id = integer(data.get("request_id"), "request_id")
            result = settle_attention(actor, request_id, source=number,
                                      withdrawal_reason=text(data, "withdrawal_reason", optional=True, maximum=500),
                                      review_evidence=text(data, "review_evidence", optional=True, maximum=500))
            return {**result, "receipt": f"Attention request {request_id} · {result['status'].capitalize()}"}
        if name == "escalate-request-to-question":
            return escalate_request_to_question(actor, number, data)
        if name == "escalate-wait-cycle":
            return escalate_wait_cycle(actor, number, data)
        if name == "set-priority":
            return mutate("priority", actor, data, id=number, priority=text(data, "priority", maximum=10).lower())
        if name in ("set-done-verifier", "propose-done-verification", "done-verification", "record-done-verdict"):
            return completion_verification(actor, number, name, data)
        if name in ("propose-wait", "wait-verification", "record-wait-verdict", "confirm-external-wait"):
            try:
                return wait_verification(actor, number, name, data)
            except (RequestError, ledger.TextLengthConfirmationRequired, ledger.TransitionConfirmationRequired):
                raise
            except ValueError as error:
                raise RequestError(str(error), 409) from error
        if name == "advance-task":
            return advance(actor, data, number)
        if name == "handoff":
            if "owner_name" in data:
                if "owner" in data:
                    raise RequestError("Use either a name or an exact ID for the new owner.")
                project, _ = projects.identifier(projects.for_task(db(), number))
                owner = resolve_assignee(text(data, "owner_name", maximum=101), None, project)
            else:
                owner = text(data, "owner", maximum=160)
            return mutate(
                "transfer", actor, data, id=number, note=writing_text(data, "note"),
                dri=owner, guard=ownership_guard(number, data, name),
            )
        if name == "delete-activity":
            return delete_activity(actor, number, integer(data.get("event"), "Activity ID"))
        if name == "record-activity":
            return record_activity(actor, number, data)
        if name == "backfill-activity":
            return backfill_activity(actor, number, data)
        if name == "record-decision":
            return record_ticket_decision(actor, number, data)
        if name == "record-checkpoint":
            return record_ticket_checkpoint(actor, number, data)
        if name in ("delegate", "register-subagent"):
            role = text(data, "role", maximum=30)
            if role not in ("build", "review"):
                raise RequestError("Choose build or review.")
            handle = None
            if name == "register-subagent":
                if actor["kind"] != "agent":
                    raise RequestError("Only a signed agent can register a runtime subagent.", 403)
                handle = text(data, "handle", maximum=200)
                worker = require_person(actor["ledger_key"], "agent", task_id=number)
            else:
                worker = require_person(text(data, "worker", maximum=160), "agent", task_id=number)
            return mutate(
                "delegate", actor, data, id=number, worker=worker, registration_handle=handle,
                role=role, brief=writing_text(data, "brief"), effort=text(data, "effort", optional=True, maximum=30) or "high",
                model=text(data, "model", optional=True, maximum=ledger.WORKER_RUNTIME_FIELDS["model"]),
                runtime=text(data, "runtime", optional=True, maximum=ledger.WORKER_RUNTIME_FIELDS["runtime"]),
            )
        if name == "watch-task":
            if "watch_mode" in data:
                return save_explicit_watch_mode(actor, number, data)
            watch = str(data.get("watch", "true")).lower()
            if watch not in ("true", "false"):
                raise RequestError("watch must be true or false.")
            return mutate("watch" if watch == "true" else "unwatch", actor, data, id=number)
        if name == "link-github":
            try:
                source_key, target = linked_source(text(data, "github_url", maximum=400))
            except ValueError as error:
                raise RequestError(str(error)) from error
            return mutate(
                "link-source", actor, data, id=number, kind="github", key=source_key, target=target,
                reuse_github=True,
            )
        if name == "link-reference":
            return save_reference(actor, number, data)
        if name == "remove-ticket-link":
            return remove_ticket_link(actor, number, data)
        if name == "fetch-github":
            return fetch_github(actor, number, data)
        raise RequestError("Unknown Tasks action.", 404)

    if external_agent_auth:
        from tasks_raft import invoke_action

        wake_report_scope = {"my-next", wake_reports.ACTION}

        def external_now():
            return datetime.fromisoformat(ledger.timestamp()).astimezone(timezone.utc)

        def external_manager(*, write=True):
            actor = current_actor("human", write=write, required=True)
            if not manages_external_enrollments(actor):
                raise RequestError("Use this board's authenticated enrollment manager.", 403)
            return actor

        def require_enrollment_manager(connection, actor, project, actions):
            require_visible_project(connection, project)
            if not external_grant_enabled(project, actions):
                raise RequestError("This enrollment is unavailable in the selected project.", 403)
            if manages_external_enrollments(actor) or (
                actions == external_agents.TEAM_ACTIONS_VALUE and g.get("personal_agent_api") is None
                and projects.manages(connection, project, actor["ledger_key"])
            ):
                return
            raise RequestError("Use a signed-in enrollment manager for this project.", 403)

        def external_credential_allowed(connection, project, principal, actions, person=None):
            if not external_grant_enabled(project, actions):
                return False
            if person is None:
                person = profiles.get(connection, principal)
            if actions == github_wait_watcher.ENROLLMENT_VALUE and github_wait_watcher.scope_repository(
                connection, project, principal, project_extensions,
            ) is None:
                return False
            return project_agent(person, project) and ring1.visible(connection, project, principal)

        def manage_board_watcher_config():
            write = request.method == "PUT"
            manager = external_manager(write=write)
            transaction = tasks_storage.write if write else tasks_storage.read
            with transaction(db()) as connection:
                config = board_watcher_config.read(connection)
                if write:
                    if config["owner"] is None:
                        raise RequestError("Enroll a configured board watcher first.", 409)
                    data = json_body({"settings", "expected_revision"})
                    try:
                        config, changed = board_watcher_config.save(
                            connection, config, data.get("settings"), data.get("expected_revision"),
                        )
                    except watcher_config.StaleRevision as error:
                        raise RequestError(str(error), 409) from error
                    except ValueError as error:
                        raise RequestError(str(error)) from error
                    if changed:
                        audit.record(connection, scope="private", actor=manager["ledger_key"],
                                     operation="save-board-watcher-config", record_type="board-watcher",
                                     record_id=str(config["revision"]), at=ledger.timestamp())
                        ledger.bump_revision(connection)
                return board_watcher_config.document(config, editable=True)

        if external_agent_pilot:
            app.route("/api/v1/board-watcher-config", methods=("GET", "PUT"))(manage_board_watcher_config)

        def watcher_agent(connection, project, key):
            person = profiles.get(connection, key)
            if (key.startswith("watcher:") or not project_agent(person, project)
                    or not ring1.visible(connection, project, key)):
                raise RequestError("Choose an eligible agent in this project.", 403)

        def watcher_ticket(connection, project, reference):
            if not isinstance(reference, str) or not reference.startswith(project + "-"):
                raise RequestError("Choose an explicit work ticket in the enrolled project.", 403)
            number = task_number(reference)
            task = ledger.get_task(connection, number)
            if (projects.row_reference(task) != reference or projects.row_project(task) != project
                    or ledger.is_knowledge(task) or ledger.task_goal_kind(connection, number)
                    or peer_asks.find(connection, number)):
                raise RequestError("Choose a work ticket in the enrolled project.", 403)
            if task["state"] in ("done", "closed"):
                raise RequestError("Choose an open work ticket.", 409)
            return task

        def watcher_scope(connection, project, actions, data):
            writes = board_watcher_config.WORK_ACTIONS.intersection(actions)
            if not writes:
                if {"agent_allowlist", "ticket_allowlist"}.intersection(data):
                    raise RequestError("Allow lists require an explicit watcher work action.")
                return None
            if set(actions) != board_watcher_config.ACTIONS | writes:
                raise RequestError("Use the board watcher configuration and selected work actions only.")
            require_active_project(connection, project)
            agents, tickets = data.get("agent_allowlist"), data.get("ticket_allowlist", [])
            if (not isinstance(agents, list) or not agents or not isinstance(tickets, list)
                    or not all(isinstance(key, str) and key for key in agents + tickets)):
                raise RequestError("Provide approved agent IDs and optional work ticket references as arrays.")
            for key in agents:
                watcher_agent(connection, project, key)
            # Persist internal task IDs so a later move cannot transfer a grant to another ticket.
            ids = [watcher_ticket(connection, project, ref)["id"] for ref in tickets]
            return {"project": project, "agents": agents, "tickets": ids}

        def watcher_work(connection, action, data, grant):
            owner, project = grant["principal"], grant["project"]
            config = board_watcher_config.read(connection)
            scope = config.get("work", {})
            if config["owner"] != owner or scope.get("project") != project:
                raise RequestError("This board watcher has no work grant here.", 403)
            require_active_project(connection, project)

            def approved(key):
                if key not in scope["agents"]:
                    raise RequestError("Choose an agent from the watcher allowlist.", 403)
                watcher_agent(connection, project, key)
                return key

            if action == "watcher-create":
                args = Namespace(project=project, by=owner, dri=approved(text(data, "dri", maximum=160)),
                                 title=text(data, "title", maximum=240), brief="", step=text(data, "step"))
                number = ledger.create_task_record(connection, args, [])
            else:
                task = watcher_ticket(connection, project, data["id"])
                number = task["id"]
                if number not in scope["tickets"] and not connection.execute(
                    "SELECT 1 FROM events WHERE task_id = ? AND action = 'add' AND actor = ?", (number, owner),
                ).fetchone():
                    raise RequestError("This ticket is outside the watcher grant.", 403)
                if (task["event_id"] != integer(data["expected_event"], "current event")
                        or task["dri"] != data["expected_owner"]
                        or (action != "watcher-annotate" and task["state"] != "ready")):
                    raise RequestError("The ticket changed. Check its current state and owner.", 409)
                approved(task["dri"])
                if action == "watcher-annotate":
                    ledger.record(connection, number, "log", owner, task["state"], text(data, "note"), None, [])
                elif action == "watcher-reassign":
                    args = Namespace(command="reassign", id=number, by=owner, note="Watcher reassignment.",
                                     dri=approved(text(data, "dri", maximum=160)),
                                     can_reassign=lambda db, row: row["id"] == number)
                    try:
                        ledger.change_ownership(connection, args, [])
                    except ValueError as error:
                        raise RequestError(str(error), 409) from error
                elif action == "watcher-wake":
                    event = task["event_id"]
                    if not projects.current_cue(connection, project, task["at"], event=event):
                        raise RequestError("Choose a Ready event from the active project.", 409)
                    if notification_log.queue_owned_ready(connection, number, event, ledger.timestamp()):
                        # The scheduler observes ticket activity. Preserve the Ready event as the deduplication key.
                        ledger.record(connection, number, "log", owner, "ready", "Requested Ready delivery.", None, [],
                                      {"ready_source_event": event})
                        ledger.bump_revision(connection, project)
                    receipt = connection.execute(
                        "SELECT acceptance FROM wake_log WHERE source_event_id = ? AND recipient = ?",
                        (event, task["dri"]),
                    ).fetchone()
                    return {"ticket": data["id"], "event_id": event,
                            "wake": receipt["acceptance"] if receipt else "not_subscribed"}
            ledger.bump_revision(connection, project)
            current = ledger.get_task(connection, number)
            return {"ticket": projects.row_reference(current), "event_id": current["event_id"]}

        def dispatch_board_watcher(action, principal, project, data):
            transaction = tasks_storage.read if action == board_watcher_config.READ else tasks_storage.write
            with transaction(db()) as connection:
                require_visible_project(connection, project)
                config = board_watcher_config.read(connection)
                if config["owner"] != principal:
                    raise RequestError("Use this board's configured watcher enrollment.", 403)
                if action == board_watcher_config.READ:
                    return board_watcher_config.document(config)
                try:
                    if action == board_watcher_config.DECLARE:
                        config, changed = board_watcher_config.declare(
                            connection, config, data["fields"], data["expected_revision"],
                        )
                    else:
                        changed = board_watcher_config.report(connection, config, data["revision"])
                except watcher_config.StaleRevision as error:
                    raise RequestError(str(error), 409) from error
                except ValueError as error:
                    raise RequestError(str(error)) from error
                if changed:
                    audit.record(connection, scope="private", actor=principal, operation=action,
                                 record_type="board-watcher", record_id=str(config["revision"]), at=ledger.timestamp())
                    ledger.bump_revision(connection)
                if action == board_watcher_config.REPORT:
                    return {"reported_revision": data["revision"]}
                return board_watcher_config.document(config)

        @app.get("/api/v1/external-agents")
        def list_team_dri_enrollments():
            actor = current_actor(required=True)
            project = project_filter(request.args)
            if project is None:
                raise RequestError("Choose one project.")
            with tasks_storage.read(db()) as connection:
                require_enrollment_manager(connection, actor, project, external_agents.TEAM_ACTIONS_VALUE)
                return {"items": [dict(row) for row in external_agents.team_enrollments(connection, project)
                                  if external_credential_allowed(connection, project, row["principal"],
                                                                 external_agents.TEAM_ACTIONS_VALUE)]}

        @app.post("/api/v1/external-agents")
        def enroll_external_agent():
            manager = current_actor(write=True, required=True)
            data = json_body({"project", "name", "principal", "actions", "ring1", "repository",
                              "agent_allowlist", "ticket_allowlist"})
            project = project_filter(data)
            principal = text(data, "principal", optional=True, maximum=160)
            name = text(data, "name", optional=principal is not None, maximum=100)
            actions = data.get("actions")
            if project is None:
                raise RequestError("Choose one project.")
            if principal is not None and name is not None:
                raise RequestError("Give a new name or choose an existing Raft Team DRI.")
            if (name is not None and not name.isprintable()) or not isinstance(actions, list) or not actions or any(
                not isinstance(action, str) or action not in external_agents.ACTION_FIELDS for action in actions
            ) or len(set(actions)) != len(actions):
                raise RequestError("Provide a printable name and distinct pilot actions.")
            watcher_enrollment = set(actions) == github_wait_watcher.ENROLLMENT
            if not watcher_enrollment and ("repository" in data or github_wait_watcher.ACTIONS.keys() & set(actions)):
                raise RequestError("Use the dedicated GitHub wait watcher enrollment actions and a repository.")
            repository = None
            if watcher_enrollment:
                try:
                    repository = github_wait_watcher.canonical_repository(data.get("repository"))
                except github_wait_watcher.Rejected as error:
                    raise RequestError(str(error), error.status) from error
            if (principal is not None or external_agents.REVIEW_ACTION in actions) and set(actions) != external_agents.TEAM_ACTIONS:
                raise RequestError("Use the Team DRI work and review actions for this enrollment.")
            if wake_reports.ACTION in actions and not wake_report_scope <= set(actions):
                raise RequestError("Wake reports require signed Inbox access.")
            if watcher_config.REPORT_ACTION in actions and watcher_config.READ_ACTION not in actions:
                raise RequestError("Config reports require watcher config access.")
            board_configured = board_watcher_config.ACTIONS.intersection(actions)
            if board_configured and board_configured != board_watcher_config.ACTIONS:
                raise RequestError("Grant all three board watcher config actions together.")
            admit_ring1 = data.get("ring1", False)
            if type(admit_ring1) is not bool:
                raise RequestError("Use a boolean Ring 1 enrollment confirmation.")
            with tasks_storage.write(db()) as connection:
                require_enrollment_manager(connection, manager, project, ",".join(sorted(actions)))
                work = watcher_scope(connection, project, actions, data)
                if watcher_enrollment and repository != github_wait_watcher.scope_repository(
                    connection, project, None, project_extensions,
                ):
                    raise RequestError("Choose the active public project's configured GitHub merge repository.", 403)
                if ring1.private(connection, project) and not admit_ring1:
                    raise RequestError("Confirm enrollment in this Ring 1 project explicitly.", 403)
                if principal is not None:
                    person = profiles.get(connection, principal)
                    if (raft_config is None or person is None or person["server_id"] != raft_config["server_id"]
                            or not project_agent(person, project)):
                        raise RequestError("Choose a verified Raft Team DRI in this project.", 404)
                    require_ring_member(connection, project, principal)
                result = external_agents.enroll(connection, base, project, name, actions, external_now(), principal=principal)
                if result is None:
                    raise RequestError("This Team DRI already has a Taskboard enrollment. Use its claim rotation.", 409)
                if watcher_enrollment:
                    connection.execute("INSERT INTO github_wait_watcher_scopes VALUES (?, ?)",
                                       (result["principal"], repository))
                    result["repository"] = repository
                if board_configured:
                    try:
                        board_watcher_config.bind(connection, result["principal"], name, work=work)
                    except ValueError as error:
                        raise RequestError(str(error), 409) from error
                    ledger.bump_revision(connection)
                if external_agents.REPORT_EXTENSION_HEALTH in actions:
                    extensions.register_external_reporter(connection, project, result["principal"])
                if principal is None and ring1.private(connection, project):
                    principal = result["principal"]
                    ring1.set_member(connection, project, principal, True)
                    audit.record(connection, scope="private", actor=manager["ledger_key"], operation="grant",
                                 record_type="ring1-member", record_id=f"{project}:{principal}", at=ledger.timestamp())
                audit.record(connection, scope="private", actor=manager["ledger_key"], operation="enroll",
                             record_type="external-agent", record_id=result["id"], at=ledger.timestamp())
                ledger.bump_revision(connection, project)
            return result, 201

        @app.post("/api/v1/external-agents/<uuid:identifier>/claim")
        def reissue_external_agent_claim(identifier):
            manager = current_actor(write=True, required=True)
            with tasks_storage.write(db()) as connection:
                enrolled = external_agents.enrollment_identity(connection, str(identifier))
                if enrolled is None:
                    raise NotFound()
                project = enrolled["project"]
                require_enrollment_manager(connection, manager, project, enrolled["actions"])
                if not external_credential_allowed(connection, project, enrolled["principal"], enrolled["actions"]):
                    raise RequestError("This external enrollment is no longer eligible in its project.", 403)
                result = external_agents.issue_claim(connection, base, str(identifier), external_now())
                if result is None:
                    raise NotFound()
                audit.record(connection, scope="private", actor=manager["ledger_key"], operation="issue-claim",
                             record_type="external-agent", record_id=str(identifier), at=ledger.timestamp())
            return result

        @app.post("/api/v1/external-agents/claim")
        def claim_external_agent():
            data = json_body({"claim", "enrollment_id"})
            enrollment_id = text(data, "enrollment_id", optional=True, maximum=36)
            if enrollment_id is not None:
                try:
                    enrollment_id = str(UUID(enrollment_id))
                except ValueError:
                    raise RequestError("Use the exact Team DRI enrollment ID.") from None
            with tasks_storage.write(db()) as connection:
                result = external_agents.exchange(connection, base, data.get("claim"), external_now(),
                                                  enrollment_id=enrollment_id, eligible=external_credential_allowed)
            if result is None:
                raise RequestError("A fresh claim issued by this board is required.", 401)
            return result

        @app.delete("/api/v1/external-agents/<uuid:identifier>")
        def revoke_external_agent(identifier):
            manager = current_actor(write=True, required=True)
            with tasks_storage.write(db()) as connection:
                enrolled = external_agents.enrollment_identity(connection, str(identifier))
                if enrolled is None:
                    raise NotFound()
                project = enrolled["project"]
                require_enrollment_manager(connection, manager, project, enrolled["actions"])
                external_agents.revoke(connection, str(identifier))
                if board_watcher_config.unbind(connection, enrolled["principal"]):
                    ledger.bump_revision(connection)
                audit.record(connection, scope="private", actor=manager["ledger_key"], operation="revoke",
                             record_type="external-agent", record_id=str(identifier), at=ledger.timestamp())
            return {"revoked": True}

        def external_review(connection, owner, project, *, task_id=None):
            reviews = query(connection).actionable_reviews(
                owner, before=None, limit=1, project=project, unlinked=True, task_id=task_id,
            )["items"]
            if reviews:
                review = reviews[0]
                return {"kind": "review", "run": f"W-{review['id']}", "id": review["task_id"],
                        "key": review["task_key"], "title": review["task_title"],
                        "brief": review["brief"], "status": review["status"]}
            return None

        def external_work(connection, owner, project, states, *, reviews=False):
            board = query(connection)
            for state in states:
                if state == "review":
                    if reviews and (review := external_review(connection, owner, project)):
                        return review
                    continue
                items = board.tasks(
                    state=state, dri=owner, project=project, limit=1, priority_order=state == "ready",
                    hide_requests=True, exclude_goals=True, exclude_recurring=True,
                )["items"]
                if items:
                    return {"kind": state, **items[0]}
            return None

        def report_external_wake(owner, project, data):
            try:
                report = wake_reports.observation(data, integer(data["source_event"], "Ready source event"))
            except ValueError as error:
                raise RequestError(str(error)) from error
            with tasks_storage.write(db()) as connection:
                require_visible_project(connection, project)
                number = task_number(data["id"])
                task = ledger.find_task(connection, number)
                if (task is None or task["dri"] != owner or projects.row_project(task) != project
                        or projects.row_reference(task) != report["ticket"]):
                    raise NotFound()
                head = external_work(connection, owner, project, ("ready",))
                current = bool(head and head["id"] == number and head["event_id"] == report["source_event"]
                               and task["state"] == "ready" and task["event_id"] == report["source_event"])
                try:
                    wake_reports.record(connection, owner, report, current, task["at"], external_now())
                except wake_reports.Conflict as error:
                    raise RequestError(str(error), 409) from error
            return {"report": {"recipient": owner, **report}}

        @app.route("/api/v1/external-agents/actions/<name>", methods=("GET", "POST"))
        def external_agent_action(name):
            scheme, _, bearer = request.headers.get("Authorization", "").partition(" ")
            grant = external_agents.authorize(db(), base, bearer, external_now()) if scheme.lower() == "bearer" else None
            if grant is None or not external_grant_enabled(grant["project"], grant["actions"]):
                raise RequestError("A valid external agent credential is required.", 401)
            granted = grant["actions"].split(",")
            g.actor = profiles.get(db(), grant["principal"])
            if g.actor is None or g.actor["kind"] != "agent":
                raise RequestError("A valid external agent credential is required.", 401)
            g.external_agent = grant
            project = grant["project"]
            require_visible_project(db(), project)
            if not external_credential_allowed(db(), project, grant["principal"], grant["actions"], g.actor):
                raise RequestError("This external enrollment is no longer eligible in its project.", 403)

            linked_team = (grant["actions"] == external_agents.TEAM_ACTIONS_VALUE
                           and g.actor["server_id"] == raft_config["server_id"])
            if linked_team:
                granted = sorted(set(granted) | external_agents.TEAM_PROJECT_ACTIONS)
            if name not in granted:
                raise RequestError("This action is outside the external agent grant.", 403)

            def dispatch_external(action, data):
                # invoke_action already checks the signed action manifest. Keep the
                # narrower field contracts for pilots and assigned worker reviews.
                project_action = linked_team and action in external_agents.TEAM_PROJECT_ACTIONS
                if not project_action and data.keys() - external_agents.ACTION_FIELDS[action]:
                    raise RequestError("This parameter is outside the external agent pilot.", 403)
                if action in github_wait_watcher.ACTIONS:
                    from tasks_github import merge_pull

                    try:
                        repository = github_wait_watcher.canonical_repository(data["repository"])
                        pull = github_wait_watcher.pull_number(data["pull"])
                        item = merge_pull(f"https://github.com/{repository}/pull/{pull}")

                        def require_grant(connection):
                            active = external_agents.authorize(connection, base, bearer, external_now())
                            if active is None:
                                raise github_wait_watcher.Rejected("A current external agent credential is required.", 401)
                            if (dict(active) != dict(grant) or ring1.dri_removed(connection, project, grant["principal"])
                                    or github_wait_watcher.scope_repository(connection, project, grant["principal"],
                                                                            project_extensions) != repository):
                                raise github_wait_watcher.Rejected("This repository is outside the current watcher grant.", 403)

                        if action == github_wait_watcher.LOOKUP:
                            with tasks_storage.read(db()) as connection:
                                require_grant(connection)
                                return github_wait_watcher.lookup(connection, project, item)
                        require_grant(db())
                        return github_wait_watcher.submit(db(), project, grant["principal"], item, data,
                                                          reader=github_reader, require_grant=require_grant)
                    except github_wait_watcher.Rejected as error:
                        raise RequestError(str(error), error.status) from error
                    except ValueError as error:
                        raise RequestError(str(error)) from error
                if "project" in data and data["project"] != project:
                    raise RequestError("Use the external agent's enrolled project.", 403)
                if "id" in data:
                    requested = text(data, "id", maximum=32)
                    try:
                        ticket_project, _ = projects.identifier(requested)
                    except ValueError as error:
                        raise RequestError(str(error)) from error
                    if ticket_project != project or "-" not in requested:
                        raise RequestError("Use an explicit ticket reference in the enrolled project.", 403)
                    require_visible_task(db(), task_number(requested))
                if project_action:
                    if action in {"create-task", "field-guidance", "my-goal-occurrences", "my-goals"}:
                        if "scope" in data:
                            raise RequestError("Use the external agent's enrolled project.", 403)
                        data["project"] = project
                    if action == "advance-task" and data.get("transition") not in ledger.PROJECT_WRITER_TRANSITIONS:
                        raise RequestError("Use an ordinary project work transition.", 403)
                elif action == "advance-task" and data.get("transition") not in ("start", "done"):
                    raise RequestError("The external agent pilot supports Start and Done.", 403)
                if action == external_agents.REVIEW_ACTION and data.get("transition") not in ("start", "report"):
                    raise RequestError("An enrolled reviewer can start or report their assigned reviews.", 403)
                if action == "my-next":
                    work = None
                    if "advance-task" in granted or wake_reports.ACTION in granted:
                        states = ("ready", "review", "in_progress") if "advance-task" in granted else ("ready",)
                        with tasks_storage.read(db()) as connection:
                            require_visible_project(connection, project)
                            item = external_work(connection, grant["principal"], project, states,
                                                 reviews=external_agents.REVIEW_ACTION in granted)
                            work = inbox_work_result(item)
                            if item and item["kind"] == "review":
                                work["run"] = item["run"]
                            if item and item["kind"] == "ready" and wake_reports.ACTION in granted:
                                work["source_event"] = item["event_id"]
                    return {"work": work}
                if action == wake_reports.ACTION:
                    if not wake_report_scope <= set(granted):
                        raise RequestError("Wake reports require signed Inbox access.", 403)
                    return report_external_wake(grant["principal"], project, data)
                if action in board_watcher_config.WORK_ACTIONS:
                    with tasks_storage.write(db()) as connection:
                        active = external_agents.authorize(connection, base, bearer, external_now())
                        if active is None:
                            raise RequestError("A current watcher enrollment is required.", 401)
                        if dict(active) != dict(grant) or not external_credential_allowed(
                            connection, project, grant["principal"], grant["actions"],
                        ):
                            raise RequestError("This watcher grant is no longer current.", 403)
                        return watcher_work(connection, action, data, grant)
                if action in board_watcher_config.ACTIONS:
                    return dispatch_board_watcher(action, grant["principal"], project, data)
                if action == external_agents.REPORT_EXTENSION_HEALTH:
                    sequence = data["sequence"]
                    events_reported = data["events_reported"]
                    if (type(sequence) is not int or not 1 <= sequence <= 2**63 - 1
                            or type(events_reported) is not int or not 0 <= events_reported <= 2**63 - 1):
                        raise RequestError("Provide a positive integer sequence and a nonnegative integer event count.")
                    with tasks_storage.write(db()) as connection:
                        require_visible_project(connection, project)
                        if not extensions.report_external_success(
                            connection, project, grant["principal"], sequence, events_reported, ledger.timestamp(),
                        ):
                            raise RequestError("Use a new sequence and a cumulative event count that has not decreased.", 409)
                    return {"project": project, "extension_id": grant["principal"],
                            "sequence": sequence, "events_reported": events_reported}
                if action == watcher_config.READ_ACTION:
                    return {"project": project, "editable": False, **watcher_config.read(
                        db(), project, report_conflicts=inherited_conflict_setting(project),
                    )}
                if action == watcher_config.REPORT_ACTION:
                    if watcher_config.READ_ACTION not in granted:
                        raise RequestError("Config reports require watcher config access.", 403)
                    try:
                        applied = watcher_config.revision(data["revision"])
                    except ValueError as error:
                        raise RequestError(str(error)) from error
                    with tasks_storage.write(db()) as connection:
                        require_visible_project(connection, project)
                        current = watcher_config.read(connection, project, report_conflicts=inherited_conflict_setting(project))
                        if applied != current["revision"]:
                            raise RequestError("Read the current project config before reporting an applied revision.", 409)
                        extensions.report_success(connection, project, grant["principal"], ledger.timestamp(),
                                                  applied_revision=applied)
                    return {"project": project, "reported_revision": applied}
                if action == "my-queue":
                    data["project"] = project
                if action == "context":
                    return {
                        "actor": actor_profile(g.actor), "board": base + "/", "project": project,
                        "default_project": project, "actions": granted,
                        "authentication": "external-agent",
                        **cli_version_notice(release_source, data.get("cli_version")),
                        **({"transitions": list(ledger.PROJECT_WRITER_TRANSITIONS)} if linked_team else {}),
                        **({"repository": github_wait_watcher.scope_repository(db(), project, grant["principal"],
                                                                               project_extensions)}
                           if grant["actions"] == github_wait_watcher.ENROLLMENT_VALUE else {}),
                    }
                if action in {"task", "my-queue"}:
                    return compatible_answer_read(
                        lambda projection: external_agents.action_result(
                            action, dispatch_action(action, data, answer_projection=projection),
                        ),
                        signed=True,
                    )
                return external_agents.action_result(action, dispatch_action(action, data))

            return invoke_action(name, dispatch_external)

    if raft_config:
        from tasks_raft import (
            ACTION_MANIFEST_PATH, CODEX_SNAPSHOT_ACTION, STANDING_RAFT_ACTIONS, STANDING_RAFT_REQUIRED, register_actions,
        )

        def dispatch(name, data):
            if name == local_dri.DELIVERY_ACTION:
                return read_local_dri_delivery(data)
            if name == "my-ready-wake-history":
                return own_ready_wake_history(data)
            if name == CODEX_SNAPSHOT_ACTION:
                return upload_codex_snapshot(data)
            if name in {
                "task", "my-queue", "board-tasks", "unassigned-tasks", "tagged-tasks", "task-activity", "my-watches", "my-activity",
                "search-tasks", "search-with-decisions", "search-activity", "search-results", "search-result",
                "my-requested-asks", "my-sent-requests", "goal-outcome", "reports-summary",
            }:
                result = compatible_answer_read(
                    lambda projection: dispatch_action(name, data, answer_projection=projection), signed=True,
                )
            else:
                result = dispatch_action(name, data)
            if name not in RESOURCE_ACTIONS and name not in ("dependency-edges", "hourly-alert-inventory") and "next_step" not in result:
                result["next_step"] = agent_guidance.next_step(name, data, result)
            if name == "my-next" and data.get("for_wake") != "true" and (
                result.get("ranked_items") or result.get("goal_occurrences") or result.get("wait_review")
            ):
                result["inbox_batch_guidance"] = INBOX_BATCH_GUIDANCE
            receipt_transitions = {"advance-task": ("done",), peer_asks.COMMAND: ("result", "manual-result")}.get(name)
            if name == "handoff" or (receipt_transitions and data["transition"].strip() in receipt_transitions):
                number = task_number(data["id"])
                project, _ = projects.identifier(projects.for_task(db(), number))
                result["next_action"] = next_action_after_write(current_actor(required=True)["ledger_key"], project)
            return result

        register_actions(app, public_url=base, client_id=raft_config["client_id"], dispatch=dispatch,
                         codex_snapshot_upload=codex_snapshot_uploader is not None,
                         demo_review=demo_review_config is not None, api_usage=api_usage,
                         attachments=attachment_storage is not None,
                         local_dri_delivery_reads=local_dri_delivery_reads)

    if prefix:
        mounted = DispatcherMiddleware(NotFound(), {prefix: app.wsgi_app})

        def board_mount(environ, start_response):
            if environ.get("PATH_INFO") == prefix:
                query_string = environ.get("QUERY_STRING")
                destination = base + "/" + ("?" + query_string if query_string else "")
                return redirect(destination, code=308)(environ, start_response)
            return mounted(environ, start_response)

        app.wsgi_app = board_mount

    if not (local_readonly or marketplace):
        app_entry = app.wsgi_app
        expected = portal_upstream_token.encode()

        def portal_entry(environ, start_response):
            provided = environ.pop(PORTAL_TOKEN_HEADER, "").encode()
            if not compare_digest(provided, expected):
                denied = Response(
                    '{"error":"Portal authorization required."}', status=403, mimetype="application/json",
                    headers={"Cache-Control": "no-store"},
                )
                return denied(environ, start_response)
            return app_entry(environ, start_response)

        app.wsgi_app = portal_entry
    if local_readonly and postgres_dsn:
        from taskboard_server.postgres_features import Preview
        app.extensions["local_preview"] = Preview(postgres_dsn)
    elif local_readonly:
        # Keep the directory alive across requests, including WebSocket reads.
        preview = TemporaryDirectory(prefix="taskboard-preview-")
        try:
            path = preview_snapshot(path, preview.name)
            prepare_board(None)
            app.extensions["local_preview"] = preview
        except BaseException:
            preview.cleanup()
            raise
    return app


def serve(database, host, port, *, local_readonly, portal_reader=False, websocket_revisions=False,
          marketplace_root=None, postgres_dsn=None, server_config=None, schema_operation=None, app_from=None,
          validate_retained=False, retained_policy=None, retained_worker_validated=None):
    from waitress import serve as run_wsgi
    from taskboard_server import installer_witness
    from tasks_github import service_settings as github_settings

    if websocket_revisions:
        try:
            from tasks_revision_socket import serve_revision_socket
        except ModuleNotFoundError as error:
            raise RuntimeError("Install the WebSocket extra with uv sync --frozen --extra websocket.") from error
    if schema_operation is None:
        port = integer(port, "port", maximum=65535)
        if host not in ("127.0.0.1", "::1"):
            raise ValueError("Bind to a loopback address and use the approved HTTPS reverse proxy for shared access.")
        if not (DIST / "index.html").is_file():
            raise ValueError(FRONTEND_BUILD_HELP)
    if retained_worker_validated is not None and not validate_retained:
        raise ValueError("Worker confirmation requires retained validation.")
    if bool(validate_retained) != (retained_policy is not None):
        raise ValueError("Supply retained validation and policy together.")
    if validate_retained and any(name in os.environ for name in (
        runtime_stage_sample.CONFIG, runtime_stage_sample.REPORT_CONFIG,
        installer_witness.CONFIG, "TASKS_DEV_ONGOING_TRACE",
    )):
        raise ValueError("Retained validation excludes worker sampling and witnesses.")
    if validate_retained and (server_config is not None or os.environ.get("TASKS_SERVER_CONFIG")
                              or schema_operation is not None or not portal_reader or not websocket_revisions
                              or local_readonly or marketplace_root or postgres_dsn or os.environ.get("TASKS_JOB_PLAN")):
        raise ValueError("Retained validation requires the fixed SQLite portal without a TOML or job plan.")
    settings = projects.load_server_settings(server_config or os.environ.get("TASKS_SERVER_CONFIG") or None)
    schema_startup = "validate-only" if validate_retained else startup_schema.startup_policy(settings)
    initial_project = projects.configured_initial_project(settings)
    source_icon_rules = source_icons.parse_rules((settings or {}).get("source_icon_rules"))
    agent_guidance = tasks_guidance.load(os.environ.get("TASKS_AGENT_GUIDANCE_FILE"))
    marketplace = marketplace_root is not None
    oidc_config = oidc_auth.configuration(os.environ)
    if oidc_config is not None and (local_readonly or portal_reader or marketplace):
        raise ValueError("Use OpenID Connect in shared mode with authenticated readers.")
    portal_upstream_token = None
    if local_readonly:
        url_host = f"[{host}]" if ":" in host else host
        url = f"http://{url_host}:{port}"
        config = None
    else:
        url = os.environ.get("TASKS_PUBLIC_URL")
        if not marketplace:
            portal_upstream_token = os.environ.get("TASKS_PORTAL_UPSTREAM_TOKEN")
        if not url or (not marketplace and not portal_upstream_token):
            raise ValueError("Set TASKS_PUBLIC_URL and TASKS_PORTAL_UPSTREAM_TOKEN in the serving environment.")
        config = None
        if oidc_config is None:
            config = {
                "api_origin": os.environ.get("TASKS_RAFT_API_ORIGIN", "https://api.raft.build"),
                "server_id": None if marketplace else os.environ.get("TASKS_RAFT_SERVER_ID"),
                "client_id": os.environ.get("TASKS_RAFT_CLIENT_ID"),
                "client_secret": os.environ.get("TASKS_RAFT_CLIENT_SECRET"),
            }
            if marketplace:
                if os.environ.get("TASKS_RAFT_SERVER_ID") or os.environ.get("TASKS_PORTAL_UPSTREAM_TOKEN"):
                    raise ValueError("Start Marketplace mode in a separate environment from the private board.")
                if not config["client_id"] or not config["client_secret"]:
                    raise ValueError("Set Marketplace app credentials in the server environment.")
                config["session_dir"] = os.environ.get("TASKS_MARKETPLACE_SESSION_DIR")
            elif portal_reader and not config["client_secret"]:
                config = None
            elif not all(config.values()):
                raise ValueError(
                    "Set TASKS_RAFT_SERVER_ID, TASKS_RAFT_CLIENT_ID, and TASKS_RAFT_CLIENT_SECRET "
                    "in the serving environment for Raft sign-in."
                )
            if config and not marketplace:
                config["session_dir"] = os.environ.get("TASKS_RAFT_SESSION_DIR")
    witness = None
    stage_probe = None
    if schema_operation is None:
        witness = installer_witness.configuration(os.environ, CHECKOUT or PACKAGE)
        stage_probe = runtime_stage_sample.configuration(
            os.environ, port, lambda: release_info(CHECKOUT or PACKAGE)["commit"],
        )
        if isinstance(stage_probe, report_stage_sample.ReportAggregate):
            stage_probe.bind_incoming(CHECKOUT or PACKAGE, port)
    if stage_probe is not None and (not websocket_revisions or witness is not None):
        raise ValueError("Use stage sampling on the revision-socket server in its own sample window.")
    if witness is not None and (local_readonly or marketplace or urlsplit(url).path.rstrip("/") != "/tasks"):
        raise ValueError(f"Use {installer_witness.CONFIG} on the shared /tasks mount.")
    human_installation = os.environ.get("TASKS_RAFT_HUMAN_SESSION_INSTALLATION_ID")
    if human_installation is not None:
        if config is None or marketplace:
            raise ValueError("Configure durable human Raft sign-in only on a fixed-server Raft board.")
        config["human_session_installation_id"] = human_installation
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    postgres_runtime = None
    if postgres_dsn and schema_operation is None and not (local_readonly or marketplace):
        from taskboard_server.postgres_runtime import PostgresRuntime

        postgres_runtime = PostgresRuntime(postgres_dsn)
    with (ExitStack() as shutdown,
          closing(postgres_runtime) if postgres_runtime is not None else nullcontext(),
          socket.socket(family) if schema_operation is None else nullcontext() as listener):
        if listener is not None:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((host, port))
        jobs = None
        if schema_operation is None and os.environ.get("TASKS_JOB_PLAN"):
            from taskboard_server import job_host

            if local_readonly or marketplace:
                raise ValueError("Job placement requires a fixed shared board.")
            jobs = job_host.load(os.environ["TASKS_JOB_PLAN"], "server", database=database,
                                 postgres_dsn=postgres_dsn, raft=config, enforce_placement=True)
        sqlite_runtime = None
        if jobs:
            if postgres_runtime is None:
                from taskboard_server.scheduled_work import ownership
                shutdown.enter_context(ownership(jobs.ledger, "process"))
                sqlite_runtime = shutdown.enter_context(closing(tasks_storage.worker_runtime(jobs.ledger, len(jobs.scopes))))
            jobs.runtime = postgres_runtime or sqlite_runtime
        board_runtime = postgres_runtime or sqlite_runtime
        github, project_extensions = github_settings(
            os.environ, raft_sign_in=bool(config), marketplace=marketplace,
            connection=board_runtime.connection if board_runtime and os.environ.get("TASKS_JOB_PLAN") else None,
        )
        if (local_readonly or (jobs and not websocket_revisions)) and current_thread() is main_thread():
            def terminate(signum, frame):
                raise SystemExit(128 + signum)

            previous = signal.signal(signal.SIGTERM, terminate)
            shutdown.callback(signal.signal, signal.SIGTERM, previous)
        if schema_operation is None:
            from taskboard_server import private_runtime

            private_worker = private_runtime.configure(
                shutdown, os.environ, config, oidc_config, marketplace=marketplace, database=database,
                postgres_dsn=postgres_dsn, retained=validate_retained, forked=websocket_revisions,
            )
        app = create_app(
            database, public_url=url, raft_config=config, oidc_config=oidc_config, postgres_dsn=postgres_dsn,
            postgres_runtime=postgres_runtime, sqlite_runtime=sqlite_runtime, local_readonly=local_readonly, portal_reader=portal_reader,
            portal_upstream_token=portal_upstream_token, github_reader=github, websocket_revisions=websocket_revisions,
            branding=site_branding.configuration(os.environ), source_icon_rules=source_icon_rules,
            codex_usage=tasks_codex_usage.configuration(os.environ),
            agent_usage_snapshot=tasks_agent_usage.configuration(os.environ),
            api_usage=os.environ.get("TASKS_API_USAGE") == "1",
            codex_snapshot_uploader=os.environ.get("TASKS_CODEX_SNAPSHOT_UPLOADER_SUBJECT") or None,
            codex_snapshot_upload_sources=os.environ.get("TASKS_CODEX_SNAPSHOT_UPLOAD_SOURCES"),
            personal_codex_pilot=personal_codex.configuration(os.environ),
            personal_agent_tailnet_subject=os.environ.get("TASKS_PERSONAL_AGENTS_TAILNET_SUBJECT"),
            local_dri_delivery_reads=os.environ.get("TASKS_LOCAL_DRI_DELIVERY_READS") == "1",
            agent_guidance=agent_guidance, initial_project=initial_project,
            progress_prompt_minutes=os.environ.get("TASKS_PROGRESS_PROMPT_MINUTES"),
            browser_push_config=(browser_push.operator_configuration(os.environ)
                                 if (config or oidc_config is not None) and not marketplace else None),
            project_extensions=project_extensions,
            stats_github_coverage_projects=[
                value.strip()
                for value in os.environ.get("TASKS_STATS_GITHUB_COVERAGE_PROJECTS", "").split(",")
                if value.strip()
            ],
            github_webhook_secrets=os.environ.get("TASKS_GITHUB_WEBHOOK_SECRETS"),
            demo_review_config=os.environ.get("TASKS_DEMO_REVIEW") or None,
            runtime_enrollments=runtime_observations.configuration(os.environ),
            runtime_stage_probe=stage_probe,
            dev_ongoing_trace=os.environ.get("TASKS_DEV_ONGOING_TRACE"),
            decision_answer_edits=os.environ.get("TASKS_DECISION_ANSWER_EDITS") == "1",
            external_agent_pilot=os.environ.get("TASKS_EXTERNAL_AGENT_PILOT") == "1",
            team_dri_project=os.environ.get("TASKS_TEAM_DRI_PROJECT"),
            github_wait_watcher_project=os.environ.get("TASKS_GITHUB_WAIT_WATCHER_PROJECT"),
            external_agent_manager=os.environ.get("TASKS_EXTERNAL_AGENT_MANAGER") or None,
            attachment_storage=tasks_attachments.configured_storage(
                os.environ.get("TASKS_ATTACHMENT_BACKEND"), os.environ.get("TASKS_ATTACHMENT_DIRECTORY"),
                postgres=bool(postgres_dsn),
            ),
            public_raft_channel_urls=os.environ.get("TASKS_PUBLIC_RAFT_CHANNEL_URLS"),
            creation_default_subject=os.environ.get("TASKS_NEW_TASKS_DEFAULT_SUBJECT")
            if not (local_readonly or marketplace) else None,
            marketplace_root=marketplace_root,
            project_admin_subject=os.environ.get("TASKS_PROJECT_ADMIN_HUMAN_SUBJECT") or None,
            project_roster=projects.parse_roster(os.environ.get("TASKS_PROJECT_ROSTER"))
            if not (local_readonly or marketplace) else None,
            release_queue_ticket=(os.environ.get("TASKS_RELEASE_QUEUE_TICKET", releases.DEFAULT_QUEUE_TICKET) or None)
            if not marketplace else None,
            peer_review_advisory_projects=[
                value.strip() for value in os.environ.get("TASKS_PEER_REVIEW_ADVISORY_PROJECTS", "").split(",")
                if value.strip()
            ],
            github_merge_projects=[
                value.strip() for value in os.environ.get("TASKS_GITHUB_MERGE_PROJECTS", "").split(",") if value.strip()
            ],
            watcher_measurement_ticket=(os.environ.get("TASKS_WATCHER_MEASUREMENT_TICKET") or None)
            if not marketplace else None,
            schema_startup=schema_startup,
            schema_operation=schema_operation, app_from=app_from, validate_retained=validate_retained, retained_policy=retained_policy,
        )
        if local_readonly:
            shutdown.callback(app.extensions["local_preview"].cleanup)
        if schema_operation is not None:
            return app
        if witness is not None:
            app.wsgi_app = witness.wrap(app.wsgi_app)
        print(f"Taskboard at {url.rstrip('/')}/", flush=True)
        if websocket_revisions:
            serve_revision_socket(
                app, listener, witness=witness, runtime_stage_probe=stage_probe, jobs=jobs,
                private_worker=private_worker,
                check_policy=(app.extensions["retained_policy_check"] if validate_retained
                              else app.extensions.get("current_schema_check")),
                retained_worker_validated=retained_worker_validated,
            )
        else:
            if jobs:
                shutdown.enter_context(jobs.running())
            with witness.serving() if witness is not None else nullcontext():
                run_wsgi(app, sockets=[listener], max_request_body_size=profiles.MAX_AVATAR_BYTES * 2)
