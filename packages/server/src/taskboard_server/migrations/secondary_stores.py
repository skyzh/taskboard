"""Worker state shared by every service on the same board."""

from taskboard_server.migrations import goal_wake_state, ready_backlog


SCHEMA = (
    *goal_wake_state.SCHEMA,
    *ready_backlog.SCHEMA,
    """CREATE TABLE ready_signal_scopes (
        owner TEXT PRIMARY KEY, board_url TEXT NOT NULL, through_event BIGINT NOT NULL
    )""",
    """CREATE TABLE ready_signals (
        owner TEXT NOT NULL, event_id BIGINT NOT NULL, task_id BIGINT NOT NULL, ready_at TEXT NOT NULL,
        receipt TEXT, acknowledged_at TEXT, PRIMARY KEY(owner,event_id), UNIQUE(owner,receipt)
    )""",
    """CREATE TABLE merge_signal_scope (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), board_url TEXT NOT NULL, after_event BIGINT NOT NULL
    )""",
    """CREATE TABLE merge_deliveries (
        task_id BIGINT NOT NULL, squash TEXT NOT NULL, event_id BIGINT NOT NULL UNIQUE, owner TEXT NOT NULL,
        receipt TEXT NOT NULL UNIQUE, delivered_at TEXT NOT NULL, PRIMARY KEY(task_id,squash)
    )""",
    """CREATE TABLE sender_handover (
        scope TEXT NOT NULL, project TEXT NOT NULL, through_event BIGINT NOT NULL, PRIMARY KEY(scope, project)
    )""",
    "CREATE TABLE directory_scan_claims (server TEXT PRIMARY KEY, slot TEXT NOT NULL)",
    """CREATE TABLE github_rest_attempts (
        started_at DOUBLE PRECISION NOT NULL,
        lane TEXT NOT NULL CHECK (lane IN ('deploy', 'events')),
        authenticated INTEGER NOT NULL CHECK (authenticated IN (0, 1))
    )""",
    "CREATE INDEX github_rest_attempts_started_at ON github_rest_attempts (started_at)",

    """CREATE TABLE sender_journal (
        scope TEXT NOT NULL,
        event_key TEXT NOT NULL,
        slot TEXT CHECK (slot IN ('active', 'recovery')),
        document TEXT NOT NULL,
        members TEXT NOT NULL,
        metadata TEXT NOT NULL,
        PRIMARY KEY (scope, event_key),
        UNIQUE (scope, slot)
    )""",
    "CREATE TABLE sender_journal_scopes (scope TEXT PRIMARY KEY, metadata TEXT NOT NULL)",
    """CREATE TABLE worker_imports (
        source TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, imported BIGINT NOT NULL
    )""",
)

KEYS = {
    "sender_ready_backlog": ["scope", "project"],
    "goal_wake_handoff": ["scope"],
    "goal_wake_cue": ["scope", "key"],
    "ready_signal_scopes": ["owner"],
    "ready_signals": ["owner", "event_id"],
    "merge_signal_scope": ["singleton"],
    "merge_deliveries": ["task_id", "squash"],
    "sender_handover": ["scope", "project"],
    "directory_scan_claims": ["server"],
    "github_rest_attempts": [],
    "sender_journal": ["scope", "event_key"],
    "sender_journal_scopes": ["scope"],
    "worker_imports": ["source"],
}
TABLES = tuple(KEYS)


def require(connection):
    from sqlalchemy import inspect

    catalog = inspect(connection)
    for table, keys in KEYS.items():
        if not catalog.has_table(table) or catalog.get_pk_constraint(table)["constrained_columns"] != keys:
            raise ValueError(f"Missing or invalid worker table {table}.")
    for table, columns in {
        "sender_journal": ["scope", "slot"],
        "ready_signals": ["owner", "receipt"],
        "merge_deliveries": ["event_id"],
    }.items():
        required = [columns]
        if table == "merge_deliveries":
            required.append(["receipt"])
        unique = [key["column_names"] for key in catalog.get_unique_constraints(table)]
        if any(key not in unique for key in required):
            raise ValueError(f"Missing required uniqueness for {table}.")
    fields = {
        "sender_journal": "scope event_key slot document members metadata",
        "sender_journal_scopes": "scope metadata",
        "sender_handover": "scope project through_event",
        "worker_imports": "source fingerprint imported",
        "directory_scan_claims": "server slot",
        "github_rest_attempts": "started_at lane authenticated",
        "ready_signal_scopes": "owner board_url through_event",
        "ready_signals": "owner event_id task_id ready_at receipt acknowledged_at",
        "merge_signal_scope": "singleton board_url after_event",
        "merge_deliveries": "task_id squash event_id owner receipt delivered_at",
        "goal_wake_handoff": "scope busy episode drain_event",
        "goal_wake_cue": "scope key ticket day completed_checks outcome reminder",
        "sender_ready_backlog": "scope project episode active document accepted retry_at",
    }
    for table, names in fields.items():
        if [col["name"] for col in catalog.get_columns(table)] != names.split():
            raise ValueError(f"Invalid worker columns for {table}.")
