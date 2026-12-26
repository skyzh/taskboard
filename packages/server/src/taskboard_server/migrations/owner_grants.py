"""Additional project owners. The primary owner remains in projects.dri."""


SCHEMA = """
    CREATE TABLE IF NOT EXISTS project_owner_grants (
        project TEXT NOT NULL REFERENCES projects (prefix),
        principal TEXT NOT NULL,
        PRIMARY KEY (project, principal)
    )
"""


def pre_registry_seed(connection, tables):
    """The original standalone SQLite ledger had no project registry or project keys."""
    if set(tables) != {
        "activity_deletions", "assignee_watches", "board_settings", "events", "merge_candidates",
        "milestones", "peer_asks", "project_maintenance", "recurring_definitions", "recurring_occurrences",
        "source_deliveries", "sources", "task_link_exclusions", "task_references", "task_sources",
        "task_steps", "task_tags", "task_watches", "tasks", "worker_runs",
    }:
        return False
    # Only the original empty settings and maintenance tables are known seeds.
    # Either can retain project history even when the registry itself was lost.
    if connection.exec_driver_sql("SELECT 1 FROM main.board_settings LIMIT 1").first():
        return False
    if connection.exec_driver_sql("SELECT 1 FROM main.project_maintenance LIMIT 1").first():
        return False
    schedule = connection.exec_driver_sql("PRAGMA main.table_xinfo(recurring_definitions)")
    if [row[1] for row in schedule] != [
        "id", "owner", "schedule_key", "title", "step", "cadence_hours", "first_at", "next_at", "state",
    ]:
        return False
    columns = connection.exec_driver_sql("PRAGMA main.table_xinfo(tasks)")
    return [row[1] for row in columns] == ["id", "title", "dri", "brief", "priority", "eta", "record_kind"]


def require_history(tables):
    if "project_owner_grants" not in tables:
        raise ValueError("Missing project_owner_grants. Verify owner history before preparing this ledger.")


def install(connection):
    connection.execute(SCHEMA)
