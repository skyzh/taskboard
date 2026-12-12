"""Install or adopt the Goal occurrence and assessment indexes."""

from alembic import op

from taskboard_server.migrate import require_goal_evidence_indexes
from taskboard_server.migration_adapter import MigrationAdapter

revision = "0015_goal_evidence"
down_revision = "0014_worker_start"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    db = MigrationAdapter(connection)
    if connection.dialect.name == "sqlite":
        occurrence = "json_extract(context, '$.goal_occurrence')"
        assessment = "json_type(context, '$.goal_assessment')"
    else:
        occurrence = "(CAST(context AS jsonb) #>> '{goal_occurrence}')"
        # Preserve the existing translation of SQLite's JSON string type.
        kind = "jsonb_typeof(CAST(context AS jsonb) #> '{goal_assessment}')"
        assessment = f"CASE {kind} WHEN 'string' THEN 'text' ELSE {kind} END"
    db.execute(
        "CREATE INDEX IF NOT EXISTS events_goal_occurrence ON events "
        f"(task_id, actor, {occurrence}, id) WHERE action = 'log' AND {occurrence} IS NOT NULL"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS events_goal_assessment ON events "
        "(task_id, actor, RTRIM(REPLACE(at, '+00:00', ''), 'Z') DESC, id DESC) "
        f"WHERE action = 'log' AND {assessment} = 'object'"
    )
    require_goal_evidence_indexes(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
