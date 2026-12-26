"""SQLite lookup for Summary goal occurrence and completion events."""

REVISION = "0026_summary_owner"
INDEX = (
    "events_summary_owner ON events(task_id) WHERE action='log' AND "
    "(json_extract(context,'$.goal_occurrence') IS NOT NULL OR "
    "json_extract(context,'$.goal_run.stage')='complete')"
)


def require(connection):
    if connection.dialect.name == "sqlite":
        definition = connection.exec_driver_sql(
            "SELECT sql FROM sqlite_schema WHERE type='index' AND name='events_summary_owner'"
        ).scalar()
        if definition != "CREATE INDEX " + INDEX:
            raise ValueError("Missing or invalid events_summary_owner index.")
