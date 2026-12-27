"""Configuration and task effects for the board's bundled extensions."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import re

from taskboard_client.references import prefix
from taskboard_server.watcher_config import FIRST_MANAGED_REVISION
from tasks_github_ci import TrackedCheck
from tasks_source_adapters import ADAPTERS, configured_origin

from taskboard_server import watcher_identity
import tasks_core as ledger
import tasks_projects as projects
import tasks_storage
import tasks_wait_verifier as wait_verifier


STATUS = "github-status"
EVENTS = "github-events"
STAMP_REVIEWS = "stamp-reviews"
ACTOR = "GitHub extension"
STALE_AFTER = timedelta(hours=1)
REPOSITORY = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
ENVIRONMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ./_-]{0,79}")
COMMIT = re.compile(r"[0-9a-f]{40}")
ACTIVITY_TYPE = re.compile(r"[a-z][a-z0-9_-]{0,63}")
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS github_ci_evidence (
        task_id BIGINT NOT NULL REFERENCES tasks (id),
        source_id BIGINT NOT NULL REFERENCES sources (id),
        receipt_key TEXT NOT NULL,
        head_sha TEXT NOT NULL,
        observed_at TEXT NOT NULL,
        evidence TEXT NOT NULL,
        pending INTEGER NOT NULL CHECK (pending IN (0, 1)),
        PRIMARY KEY (task_id, source_id, receipt_key)
    )""",
    """CREATE TABLE IF NOT EXISTS github_source_status (
        source_id INTEGER PRIMARY KEY REFERENCES sources (id),
        state TEXT,
        checked_at TEXT,
        attempted_at TEXT NOT NULL,
        failed INTEGER NOT NULL,
        merge_commit TEXT,
        merged_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS github_pull_conflicts (
        project TEXT NOT NULL REFERENCES projects (prefix),
        source_id INTEGER NOT NULL REFERENCES sources (id) ON DELETE CASCADE,
        state TEXT NOT NULL CHECK (state IN ('clean', 'conflict', 'inactive')),
        episode BIGINT NOT NULL,
        read_started_ns BIGINT NOT NULL,
        PRIMARY KEY (project, source_id)
    )""",
    """CREATE TABLE IF NOT EXISTS extension_deliveries (
        task_id INTEGER NOT NULL REFERENCES tasks (id),
        source_id INTEGER NOT NULL REFERENCES sources (id),
        observation TEXT NOT NULL,
        PRIMARY KEY (task_id, source_id, observation)
    )""",
    """CREATE TABLE IF NOT EXISTS github_pending_merge_notifications (
        task_id BIGINT NOT NULL REFERENCES tasks (id),
        source_id BIGINT NOT NULL REFERENCES sources (id),
        observation TEXT NOT NULL,
        event_id BIGINT NOT NULL REFERENCES events (id),
        recipient TEXT NOT NULL,
        PRIMARY KEY (task_id, source_id, observation)
    )""",
    """CREATE TABLE IF NOT EXISTS extension_notifications (
        event_id INTEGER PRIMARY KEY REFERENCES events (id),
        recipient TEXT NOT NULL REFERENCES board_principals (ledger_key)
    )""",
    "CREATE INDEX IF NOT EXISTS extension_notifications_recipient ON extension_notifications (recipient, event_id)",
    """CREATE TABLE IF NOT EXISTS stamp_review_health (
        project TEXT NOT NULL REFERENCES projects (prefix),
        repository TEXT NOT NULL,
        pull TEXT NOT NULL,
        checked_at TEXT NOT NULL,
        succeeded_at TEXT,
        failure TEXT,
        PRIMARY KEY (project, repository)
    )""",
    """CREATE TABLE IF NOT EXISTS extension_health (
        project TEXT NOT NULL REFERENCES projects (prefix),
        extension_id TEXT NOT NULL,
        events_accepted BIGINT NOT NULL DEFAULT 0,
        last_report_at TEXT,
        applied_config_revision BIGINT,
        external_report_sequence BIGINT,
        PRIMARY KEY (project, extension_id)
    )""",
)


@dataclass(frozen=True)
class Actions:
    complete: bool = False
    notify_dri: bool = False


@dataclass(frozen=True)
class Deployment:
    provider: str
    environment: str
    actions: Actions


@dataclass(frozen=True)
class GitHubEvents:
    repository: str
    merge: Actions | None
    deployment: Deployment | None
    activity: dict[str, Actions]
    ci_jobs: Actions | None = None
    report_conflicts: bool = False
    tracked_checks: tuple[TrackedCheck, ...] = ()


def _actions(config):
    if (not isinstance(config, dict) or config.keys() - {"complete", "notify_dri"}
            or any(type(value) is not bool for value in config.values())):
        raise ValueError("Use boolean complete and notify_dri rule settings.")
    return Actions(**config)


def parse_checks(tracked):
    if not isinstance(tracked, list) or any(
        not isinstance(check, dict) or check.keys() != {"name", "app_id"}
        or not isinstance(check["name"], str) or not check["name"].strip() or not check["name"].isprintable()
        or type(check["app_id"]) is not int or check["app_id"] <= 0 for check in tracked
    ):
        raise ValueError("Identify tracked GitHub checks by their exact names and positive App IDs.")
    tracked_checks = tuple(TrackedCheck(**check) for check in tracked)
    if len(tracked_checks) != len(set(tracked_checks)):
        raise ValueError("List each tracked GitHub check once.")
    return tracked_checks


def _events(config):
    fields = {"repository", "merge", "deployment", "activity", "ci_jobs", "report_conflicts"}
    if (not isinstance(config, dict) or config.keys() - fields
            or not isinstance(config.get("repository"), str) or not REPOSITORY.fullmatch(config["repository"])
            or config["repository"].split("/")[1] in (".", "..")):
        raise ValueError("Name a public GitHub repository as owner/repository.")
    merge = config.get("merge", {})
    merge = None if merge is False else _actions(merge)
    deployment = None
    if "deployment" in config:
        value = config["deployment"]
        if (not isinstance(value, dict) or value.keys() - {"provider", "environment", "complete", "notify_dri"}
                or value.get("provider") not in ("pi", "github") or not isinstance(value.get("environment"), str)
                or not ENVIRONMENT.fullmatch(value["environment"])):
            raise ValueError("Choose a deployment provider (pi or github) and an environment.")
        actions = _actions({key: value[key] for key in ("complete", "notify_dri") if key in value})
        deployment = Deployment(value["provider"], value["environment"], actions)
    activity = config.get("activity", {})
    if not isinstance(activity, dict) or any(
        kind in {"merged", "pull-merged", "deployed"} or not ACTIVITY_TYPE.fullmatch(kind) for kind in activity
    ):
        raise ValueError("Choose GitHub activity event names. Configure merges and deployments separately.")
    ci_jobs = config.get("ci_jobs")
    tracked_checks = ()
    if "ci_jobs" in config:
        if not isinstance(ci_jobs, dict) or ci_jobs.keys() - {"notify_dri", "tracked_checks"}:
            raise ValueError("Set only notify_dri and tracked_checks for GitHub CI jobs.")
        tracked = ci_jobs.get("tracked_checks", [])
        tracked_checks = parse_checks(tracked)
        ci_jobs = _actions({key: value for key, value in ci_jobs.items() if key != "tracked_checks"})
    report_conflicts = config.get("report_conflicts", False)
    if type(report_conflicts) is not bool:
        raise ValueError("Use true or false for GitHub conflict reporting.")
    return GitHubEvents(config["repository"].lower(), merge, deployment, {
        kind: _actions(actions) for kind, actions in activity.items()
    }, ci_jobs, report_conflicts, tracked_checks)


def _stamp_repository(value):
    if (not isinstance(value, str) or not REPOSITORY.fullmatch(value)
            or value.split("/")[1] in (".", "..")):
        raise ValueError("Choose the Stamp-linked GitHub repository as owner/repository.")
    return value.lower()


REGISTRY = {
    STATUS: lambda value: value is True, EVENTS: _events, STAMP_REVIEWS: _stamp_repository,
}


def register_source_watcher(provider, label, validate, decode):
    """Register trusted downstream code before loading project configuration."""
    if (not isinstance(provider, str) or not re.fullmatch(r"[a-z][a-z0-9-]*", provider)
            or not isinstance(label, str) or not label.strip() or not callable(validate) or not callable(decode)):
        raise ValueError("Provide a watcher name, display label, validator and decoder.")
    extension = provider + "-events"
    if extension in REGISTRY or provider in ADAPTERS:
        raise ValueError("This watcher is already registered.")
    REGISTRY[extension] = configured_origin
    watcher_identity.NAMES[extension] = label
    ADAPTERS[provider] = validate, decode


def ensure_schema(db):
    for statement in SCHEMA:
        db.execute(statement)
    columns = tasks_storage.table_columns(db, "extension_health")
    for column in ("applied_config_revision", "external_report_sequence"):
        if column not in columns:
            db.execute(f"ALTER TABLE extension_health ADD COLUMN {column} BIGINT")


def configuration(raw):
    if raw is None:
        return {}
    try:
        document = json.loads(raw)
        if not isinstance(document, dict):
            raise ValueError("Map project prefixes to bundled extensions.")
        parsed = {}
        for project, extensions in document.items():
            project = prefix(project)
            if project in parsed or not isinstance(extensions, dict) or extensions.keys() - REGISTRY.keys():
                raise ValueError("Configure each project once and choose registered extensions.")
            if STATUS in extensions and type(extensions[STATUS]) is not bool:
                raise ValueError("Use true or false to enable or disable GitHub status.")
            parsed[project] = {key: REGISTRY[key](value) for key, value in extensions.items()}
        return parsed
    except (TypeError, ValueError) as error:
        raise ValueError(f"Invalid TASKS_PROJECT_EXTENSIONS. {error}") from None


def source_states(db, number, now=None):
    now = now or datetime.now(timezone.utc)
    rows = db.execute(
        """SELECT target, state, checked_at, failed
           FROM task_sources JOIN sources ON sources.id = task_sources.source_id
           LEFT JOIN github_source_status ON github_source_status.source_id = sources.id
           WHERE task_sources.task_id = ? AND sources.kind = 'github'""", (number,),
    )
    return {
        row["target"]: {
            "state": row["state"], "checked_at": row["checked_at"],
            "stale": bool(row["state"] and (row["failed"] or
                                           now - datetime.fromisoformat(row["checked_at"]) >= STALE_AFTER)),
        }
        for row in rows
    }


def save_status(db, source, state, checked_at, *, merge_commit=None, merged_at=None, metadata_only=False):
    db.execute(
        """INSERT INTO github_source_status VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (source_id) DO UPDATE SET
             state = COALESCE(excluded.state, github_source_status.state),
             checked_at = COALESCE(excluded.checked_at, github_source_status.checked_at),
             attempted_at = CASE WHEN ? THEN github_source_status.attempted_at ELSE excluded.attempted_at END,
             failed = excluded.failed,
             merge_commit = COALESCE(excluded.merge_commit, github_source_status.merge_commit),
             merged_at = COALESCE(excluded.merged_at, github_source_status.merged_at)
           WHERE ? >= github_source_status.attempted_at
             AND ? >= COALESCE(github_source_status.checked_at, '')""",
        (source, state, checked_at if state else None, "" if metadata_only else checked_at,
         int(state is None), merge_commit, merged_at, metadata_only, checked_at, checked_at),
    )


def report_success(db, project, extension_id, at, *, applied_revision=None):
    db.execute(
        """INSERT INTO extension_health (project, extension_id, last_report_at)
           VALUES (?, ?, ?) ON CONFLICT (project, extension_id) DO UPDATE SET
               last_report_at = excluded.last_report_at
           WHERE extension_health.last_report_at IS NULL OR excluded.last_report_at >= extension_health.last_report_at""",
        (project, extension_id, at),
    )
    if applied_revision is not None:
        db.execute(
            """UPDATE extension_health SET applied_config_revision = ?
               WHERE project = ? AND extension_id = ? AND last_report_at = ?
                 AND (applied_config_revision IS NULL OR applied_config_revision <= ? OR ? < ?)""",
            (applied_revision, project, extension_id, at, applied_revision, applied_revision, FIRST_MANAGED_REVISION),
        )


def register_external_reporter(db, project, extension_id):
    db.execute(
        "INSERT INTO extension_health (project, extension_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
        (project, extension_id),
    )


def report_external_success(db, project, extension_id, sequence, events_reported, at):
    row = db.execute(
        """SELECT external_report_sequence, events_accepted FROM extension_health
           WHERE project = ? AND extension_id = ?""", (project, extension_id),
    ).fetchone()
    previous_sequence = row["external_report_sequence"]
    if previous_sequence is not None:
        previous_count = row["events_accepted"]
        if sequence == previous_sequence and events_reported == previous_count:
            return True
        if sequence <= previous_sequence or events_reported < previous_count:
            return False
    report_success(db, project, extension_id, at)
    db.execute(
        """UPDATE extension_health SET external_report_sequence = ?, events_accepted = ?
           WHERE project = ? AND extension_id = ?""",
        (sequence, events_reported, project, extension_id),
    )
    return True


def health(db, project, configured, now):
    rows = {row["extension_id"]: row for row in db.execute(
        """SELECT extension_id, events_accepted, last_report_at, applied_config_revision
           FROM extension_health WHERE project = ? ORDER BY extension_id""", (project,),
    )}
    active = [key for key in REGISTRY if configured.get(key)]
    active.extend(key for key in rows if key.startswith("external-agent:"))
    items = []
    for extension_id in active:
        row = rows.get(extension_id)
        last_report_at = row["last_report_at"] if row is not None else None
        state = "never_reported"
        if last_report_at is not None:
            state = "stale" if now - datetime.fromisoformat(last_report_at) >= STALE_AFTER else "current"
        item = {
            "extension_id": extension_id, "state": state, "last_report_at": last_report_at,
            "events_accepted": row["events_accepted"] if row is not None else 0,
        }
        if row is not None and row["applied_config_revision"] is not None:
            item["applied_config_revision"] = row["applied_config_revision"]
        items.append(item)
    return {"project": project, "items": items}


def already_recorded(db, task_id, source_id, observation):
    return db.execute(
        "SELECT 1 FROM extension_deliveries WHERE task_id = ? AND source_id = ? AND observation = ?",
        (task_id, source_id, observation),
    ).fetchone() is not None


def accept_delivery(db, task_id, source_id, observation):
    return bool(db.execute(
        "INSERT INTO extension_deliveries VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
        (task_id, source_id, observation),
    ).rowcount)


def record_observation(db, task_id, source_id, observation, actor, note, links, context):
    from tasks_knowledge import is_archived

    if is_archived(db, task_id):
        return None
    if not accept_delivery(db, task_id, source_id, observation):
        return None
    task = ledger.get_task(db, task_id)
    event = ledger.record(db, task_id, "log", actor, task["state"], note, None, links, context)
    db.execute(
        """INSERT INTO extension_health (project, extension_id, events_accepted)
           VALUES (?, ?, 1) ON CONFLICT (project, extension_id) DO UPDATE SET
               events_accepted = extension_health.events_accepted + 1""",
        (projects.row_project(task), context["extension"]),
    )
    return task, event


def notify_dri(db, event, recipient):
    db.execute(
        """INSERT INTO extension_notifications (event_id, recipient)
           SELECT ?, ledger_key FROM board_principals WHERE ledger_key = ? AND kind = 'agent'""",
        (event, recipient),
    )


def record(db, task_id, source_id, observation, evidence, actions, *, release_wait=True, defer_merge_notification=False,
           watcher=None):
    project = projects.row_project(ledger.get_task(db, task_id))
    actor = watcher or watcher_identity.resolve(db, project, EVENTS)
    if not actor:
        return False
    context = {"extension": EVENTS, "github_event": evidence["kind"], "provider_at": evidence["at"],
               **evidence["context"]}
    saved = record_observation(
        db, task_id, source_id, observation, actor, evidence["note"], evidence["links"], context,
    )
    if saved is None:
        from tasks_knowledge import is_archived

        if evidence["kind"] != "pull-merged" or not release_wait or defer_merge_notification or is_archived(db, task_id):
            return False
        # The watcher observed Waiting. Stock intake can still notify the original DRI for that observation.
        pending = db.execute(
            """DELETE FROM github_pending_merge_notifications WHERE task_id = ? AND source_id = ? AND observation = ?
               RETURNING event_id, recipient""", (task_id, source_id, observation),
        ).fetchone()
        if pending is None:
            return False
        if actions.notify_dri:
            notify_dri(db, pending["event_id"], pending["recipient"])
        return True
    task, event = saved
    if defer_merge_notification:
        db.execute("INSERT INTO github_pending_merge_notifications VALUES (?, ?, ?, ?, ?)",
                   (task_id, source_id, observation, event, task["dri"]))
        wait_verifier.release_github_wait(db, task, source_id, event, evidence, actor=actor)
        return True
    if actions.notify_dri:
        notify_dri(db, event, task["dri"])
    if release_wait:
        wait_verifier.release_github_wait(db, task, source_id, event, evidence, actor=actor)
    if (actions.complete and task["state"] in ledger.TRANSITIONS["done"][0]
            and ledger.task_goal_kind(db, task_id) != "standing" and not ledger.peer_asks.find(db, task_id)):
        ledger.complete_from_extension(db, task, actor, evidence["note"], evidence["links"], context)
    return True
