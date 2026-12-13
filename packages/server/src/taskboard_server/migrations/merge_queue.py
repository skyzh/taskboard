"""Install the original merge queue on first adoption, before stamping a ledger."""

from sqlalchemy import inspect

from tasks_storage import postgres_ddl


MISSING_TABLE = "Taskboard is missing merge_candidates. Restore a verified backup before startup."


CREATE_QUEUE = """
    CREATE TABLE IF NOT EXISTS merge_candidates (
        submission_event_id INTEGER PRIMARY KEY REFERENCES events (id),
        task_id INTEGER NOT NULL REFERENCES tasks (id),
        candidate TEXT NOT NULL,
        target TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'submitted',
        review_event_id INTEGER REFERENCES events (id),
        status_event_id INTEGER NOT NULL REFERENCES events (id),
        squash TEXT,
        UNIQUE (task_id, candidate, target)
    )
    """
CREATE_INDEX = "CREATE INDEX IF NOT EXISTS merge_candidates_latest ON merge_candidates (task_id, submission_event_id DESC)"
SQLITE_INDEX = CREATE_INDEX.replace(" IF NOT EXISTS", "")



def initial_queue(connection):
    """Only after settings bootstrap proves an empty or supported destination."""
    catalog = inspect(connection)
    if not catalog.has_table("tasks"):
        return True
    # The pre-priority SQLite layout predates typed merge events. Never
    # infer an empty queue from a missing table on a later ledger.
    return (connection.dialect.name == "sqlite"
            and set(catalog.get_table_names()) == {"board_settings", "tasks", "events"}
            and [c["name"] for c in catalog.get_columns("tasks")] == ["id", "title", "dri", "brief"]
            and [c["name"] for c in catalog.get_columns("events")] == [
                "id", "task_id", "action", "actor", "at", "state", "note", "waiting_on", "links",
            ])


def require_queue_uniqueness(connection):
    # Only the submission primary key and the candidate/target constraint
    # may enforce uniqueness. A unique task_id would block resubmission.
    query = (
        """SELECT count(*) FROM pragma_index_list('merge_candidates') WHERE "unique" AND origin != 'pk'"""
        if connection.dialect.name == "sqlite" else
        """SELECT count(*) FROM pg_index WHERE indrelid = to_regclass('merge_candidates')
           AND indisunique AND NOT indisprimary"""
    )
    if connection.exec_driver_sql(query).scalar_one() != 1:
        raise ValueError("Taskboard merge_candidates has an unexpected unique index layout.")


def require_snapshot_queue(source, tables):
    if "merge_candidates" not in tables:
        raise ValueError(MISSING_TABLE)
    row = source.execute("""
        SELECT sql FROM sqlite_schema WHERE type = 'index'
        AND tbl_name = 'merge_candidates' AND name = 'merge_candidates_latest'
    """).fetchone()
    if not row or row[0] != SQLITE_INDEX:
        raise ValueError("Taskboard requires the exact merge_candidates_latest index.")


def install_merge_queue(connection, *, fresh):
    # Every numbered release already wrote the queue. Never replace its rows.
    if fresh:
        connection.exec_driver_sql(postgres_ddl(CREATE_QUEUE) if connection.dialect.name == "postgresql" else CREATE_QUEUE)
    connection.exec_driver_sql(CREATE_INDEX)


def require_queue_table(connection):
    """Only an intact predecessor may receive a missing index."""
    catalog = inspect(connection)
    table = "merge_candidates"
    if not catalog.has_table(table):
        raise ValueError(MISSING_TABLE)
    columns = {column["name"]: column for column in catalog.get_columns(table)}
    ids = {"submission_event_id", "task_id", "review_event_id", "status_event_id"}
    names = ids | {"candidate", "target", "status", "squash"}
    id_type = "BIGINT" if connection.dialect.name == "postgresql" else "INTEGER"
    keys = catalog.get_foreign_keys(table)
    references = {(tuple(k["constrained_columns"]), k["referred_table"], tuple(k["referred_columns"]))
                  for k in keys if k["referred_schema"] in (None, catalog.default_schema_name)}
    if (columns.keys() != names
            or any(str(columns[name]["type"]) != (id_type if name in ids else "TEXT") for name in names)
            or any(columns[name]["nullable"] != (name in {"review_event_id", "squash"})
                   for name in names - {"submission_event_id"})
            or columns["status"]["default"] not in ("'submitted'", "'submitted'::text")
            or catalog.get_pk_constraint(table)["constrained_columns"] != ["submission_event_id"]
            or not any(key["column_names"] == ["task_id", "candidate", "target"]
                       for key in catalog.get_unique_constraints(table))
            or len(keys) != 4 or references != {
                ((name,), "tasks" if name == "task_id" else "events", ("id",)) for name in ids
            }):
        raise ValueError("Taskboard requires an intact merge_candidates table before upgrade.")
