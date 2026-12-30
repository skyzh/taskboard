"""Board-wide agent delivery choices and checked-worker readback."""

from datetime import datetime, timedelta

import json

import tasks_app_wake_activity as app_wake_activity
import tasks_ring1 as ring1
import tasks_runtime_observations as runtime_observations
from tasks_storage import has_foreign_key, table_columns

MECHANISMS = frozenset({"raft_app", "off"})
DEFAULT_MECHANISM = "raft_app"
CUE_KINDS = (
    "ready", "review", "report", "readiness", "request", "decision", "reminder", "in_progress",
    "shared_ready", "worker_checkpoint", "resolved-wait", "wait-review", "ask_recheck",
    "goal_review", "goal_explore", "goal_advance", "goal_timed", "goal_deadline",
)
RUNTIME_FRESHNESS = timedelta(minutes=3)
_ENROLLMENT_SCHEMA = """CREATE TABLE IF NOT EXISTS agent_delivery_enrollments (
        owner TEXT PRIMARY KEY REFERENCES board_principals (ledger_key),
        mechanism TEXT NOT NULL CHECK (mechanism IN ('raft_app', 'off')),
        revision BIGINT NOT NULL CHECK (revision > 0)
    )"""
_RUNTIME_SCHEMA = """CREATE TABLE IF NOT EXISTS {table} (
        owner TEXT PRIMARY KEY REFERENCES board_principals (ledger_key),
        enrollment_revision BIGINT NOT NULL,
        revision TEXT NOT NULL,
        mode TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('running', 'stopped')),
        observed_at TEXT NOT NULL
    )"""


def ensure_schema(db):
    db.execute(_ENROLLMENT_SCHEMA)
    db.execute(_RUNTIME_SCHEMA.format(table="agent_delivery_runtime"))
    # An observation belongs to the agent even before a choice has been saved.
    if has_foreign_key(db, "agent_delivery_runtime", "agent_delivery_enrollments"):
        db.execute(_RUNTIME_SCHEMA.format(table="agent_delivery_runtime_upgrade"))
        db.execute("INSERT INTO agent_delivery_runtime_upgrade SELECT * FROM agent_delivery_runtime")
        db.execute("DROP TABLE agent_delivery_runtime")
        db.execute("ALTER TABLE agent_delivery_runtime_upgrade RENAME TO agent_delivery_runtime")
    columns = table_columns(db, "agent_delivery_runtime")
    if "scan" not in columns:
        db.execute("ALTER TABLE agent_delivery_runtime ADD COLUMN scan TEXT")
    if "quiet_inbox" not in columns:
        db.execute("ALTER TABLE agent_delivery_runtime ADD COLUMN quiet_inbox INTEGER NOT NULL DEFAULT 0")
    if "recovery_profile" not in columns:
        db.execute("ALTER TABLE agent_delivery_runtime ADD COLUMN recovery_profile TEXT")


def directory(db, principal, default_project, roster):
    """Use visible participated projects, applying the agent's Ring 1 grant as well."""
    visible, args = ring1.visibility(db, "prefix", principal)
    projects = db.execute(f"SELECT prefix FROM projects WHERE {visible} ORDER BY prefix", args).fetchall()
    agents = {}
    for row in projects:
        project = row["prefix"]
        for agent in runtime_observations.project_agents(
            db, project, roster if project == default_project else {}, principal=principal,
        ):
            owner = agent["ledger_key"]
            entry = agents.setdefault(owner, {
                "agent_id": owner, "name": agent["name"], "project_scopes": [],
            })
            entry["project_scopes"].append(project)
    return agents


def get(db, owner):
    row = db.execute(
        "SELECT mechanism, revision FROM agent_delivery_enrollments WHERE owner = ?", (owner,),
    ).fetchone()
    return dict(row) if row is not None else {"mechanism": DEFAULT_MECHANISM, "revision": 0}


def save(db, owner, mechanism, revision, *, same_choice=False):
    """Atomically check the expected revision and optional same-choice constraint."""
    prior = get(db, owner)
    if prior["revision"] != revision or (same_choice and prior["mechanism"] != mechanism):
        return None
    if revision and prior["mechanism"] == mechanism:
        return False
    if revision == 0:
        updated = db.execute(
            """INSERT INTO agent_delivery_enrollments (owner, mechanism, revision) VALUES (?, ?, 1)
               ON CONFLICT (owner) DO NOTHING""", (owner, mechanism),
        )
    else:
        updated = db.execute(
            """UPDATE agent_delivery_enrollments SET mechanism = ?, revision = revision + 1
               WHERE owner = ? AND revision = ?""", (mechanism, owner, revision),
        )
    return True if updated.rowcount else None


def report(db, owner, enrollment_revision, *, revision, state, observed_at, quiet_inbox=False, recovery_profile=None, scan=None):
    """Record only a readback for the enrollment the running worker checked."""
    db.execute(
        """INSERT INTO agent_delivery_runtime (
               owner, enrollment_revision, revision, mode, state, observed_at, quiet_inbox, recovery_profile, scan
           )
           SELECT principal.ledger_key, COALESCE(enrollment.revision, 0), ?, 'raft_app', ?, ?, ?, ?, ?
           FROM board_principals AS principal
           LEFT JOIN agent_delivery_enrollments AS enrollment ON enrollment.owner = principal.ledger_key
           WHERE principal.ledger_key = ? AND principal.kind = 'agent'
             AND COALESCE(enrollment.revision, 0) = ?
           ON CONFLICT (owner) DO UPDATE SET enrollment_revision = excluded.enrollment_revision,
               revision = excluded.revision, mode = excluded.mode, state = excluded.state,
               observed_at = excluded.observed_at, quiet_inbox = excluded.quiet_inbox,
               recovery_profile = excluded.recovery_profile, scan = excluded.scan
           WHERE excluded.observed_at >= agent_delivery_runtime.observed_at""",
        (revision, state, observed_at, int(quiet_inbox), recovery_profile,
         json.dumps(scan) if scan else None, owner, enrollment_revision),
    )


def coverage(db, owners, *, now):
    """Summarize the current worker readbacks for the visible configured agents."""
    counts = {"configured": 0, "handled": 0, "stopped": 0, "unknown": 0}
    if not owners:
        return counts
    placeholders = ", ".join("?" for _ in owners)
    rows = db.execute(
        f"""SELECT runtime.state, runtime.observed_at
            FROM board_principals AS principal
            LEFT JOIN agent_delivery_enrollments AS enrollment ON enrollment.owner = principal.ledger_key
            LEFT JOIN agent_delivery_runtime AS runtime ON runtime.owner = principal.ledger_key
                AND runtime.enrollment_revision = COALESCE(enrollment.revision, 0) AND runtime.mode = 'raft_app'
            WHERE principal.kind = 'agent' AND COALESCE(enrollment.mechanism, ?) = 'raft_app'
              AND principal.ledger_key IN ({placeholders})""",
        (DEFAULT_MECHANISM, *owners),
    )
    for row in rows:
        counts["configured"] += 1
        at = datetime.fromisoformat(row["observed_at"]) if row["observed_at"] is not None else None
        if at is None or not now - RUNTIME_FRESHNESS <= at <= now:
            counts["unknown"] += 1
        else:
            counts["handled" if row["state"] == "running" else "stopped"] += 1
    return counts


def status(db, entry, *, can_edit, now, own_diagnostics=False):
    owner = entry["agent_id"]
    enrollment = get(db, owner)
    observed = db.execute(
        """SELECT revision, mode, state, observed_at, quiet_inbox, recovery_profile, scan FROM agent_delivery_runtime
           WHERE owner = ? AND enrollment_revision = ?""", (owner, enrollment["revision"]),
    ).fetchone()
    recovery_profile = observed["recovery_profile"] if observed else None
    runtime = {"state": "unknown", "revision": None, "mode": None, "observed_at": None}
    backlog = None
    if observed:
        at = datetime.fromisoformat(observed["observed_at"])
        if now - RUNTIME_FRESHNESS <= at <= now:
            runtime = dict(observed)
            scan = runtime.pop("scan", None)
            if (scan and runtime["state"] == "running" and enrollment["mechanism"] != "off"
                    and (own_diagnostics or "project_scopes" in entry)):
                episodes = json.loads(scan).get("backlog")
                if episodes is not None:
                    backlog = [row for row in episodes if (
                        ring1.visible(db, row["project"], owner) if own_diagnostics
                        else row["project"] in entry["project_scopes"]
                    )]
            runtime.pop("quiet_inbox")
            runtime.pop("recovery_profile")
        else:
            runtime["observed_at"] = observed["observed_at"]
    delivery = {"state": "unknown"}
    cue = {"state": "unknown", "reason": "No current worker readback for this enrollment."}
    recovery = None
    if enrollment["mechanism"] == "off":
        delivery = {"state": "off"}
        if runtime["state"] == "stopped":
            cue = {"state": "disabled", "reason": "The worker verified that delivery is stopped."}
    elif recovery_profile is None and app_wake_activity.status(
        db, owner, None, now=now, quiet_inbox=bool(observed and observed["quiet_inbox"]),
    )["paused"]:
        reason = (
            "App delivery paused across projects after three counted notifications. "
            "Checking Inbox or logging a checkpoint won’t restart delivery. "
            "A signed task step or completed Goal occurrence can clear the pause. Leave valid waits in place."
        )
        delivery = {"state": "paused", "reason": reason}
        cue = {"state": "disabled", "reason": reason}
    elif runtime["mode"] == "raft_app" and runtime["state"] == "running":
        delivery = {"state": "enabled"}
        cue = {"state": "enabled"}
        if recovery_profile is not None:
            recovery = {"profile": recovery_profile, **app_wake_activity.idle_recovery_status(db, owner, now=now)}
    elif runtime["state"] == "stopped":
        delivery = {"state": "stopped"}
        cue = {"state": "disabled", "reason": "The worker verified that delivery is stopped."}
    stalled_cue = cue
    if recovery and not recovery["remaining"]:
        stalled_cue = {
            "state": "disabled",
            "reason": ("Idle recovery paused after three unanswered wakes." if recovery["paused"] else
                       "All three Idle recovery wakes were sent. The final response window is still open."),
        }
    return {
        **entry, **enrollment, "can_edit": can_edit, "runtime": runtime, "delivery": delivery,
        "cues": [{"kind": kind, **(stalled_cue if kind == "in_progress" else cue)} for kind in CUE_KINDS],
        **({"backlog": backlog} if backlog is not None else {}),
        **({"recovery": recovery} if recovery is not None else {}),
    }
