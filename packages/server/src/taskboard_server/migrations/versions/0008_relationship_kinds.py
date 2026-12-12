"""Expand manual relationships without changing their identities or pair uniqueness."""

from alembic import op
from sqlalchemy import inspect

from taskboard_server.migrate import require_relationship_kinds
from tasks_storage import postgres_ddl

revision = "0008_relationship_kinds"
down_revision = "0007_tasks_dri"
branch_labels = None
depends_on = None

KINDS = ("related_to", "supported_by", "originated_from", "part_of", "depends_on")


def upgrade():
    connection = op.get_bind()
    exists = inspect(connection).has_table("task_relationships")
    postgres = connection.dialect.name == "postgresql"
    execute = connection.exec_driver_sql
    if exists and postgres:
        execute("ALTER TABLE task_relationships DROP CONSTRAINT task_relationships_kind_check")
        execute(f"ALTER TABLE task_relationships ADD CHECK (kind IN {KINDS})")
    else:
        if exists:
            execute("ALTER TABLE task_relationships RENAME TO previous_relationships")
        table = f"""CREATE TABLE task_relationships (
            id INTEGER PRIMARY KEY,
            source TEXT NOT NULL,
            target TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN {KINDS}),
            CHECK (source <> target)
        )"""
        execute(postgres_ddl(table) if postgres else table)
        if exists:
            execute("""INSERT INTO task_relationships (id, source, target, kind)
                       SELECT id, source, target, kind FROM previous_relationships""")
            execute("DROP TABLE previous_relationships")
        execute("""CREATE UNIQUE INDEX task_relationships_pair ON task_relationships (
            (CASE WHEN source < target THEN source ELSE target END),
            (CASE WHEN source < target THEN target ELSE source END)
        )""")
        execute("CREATE INDEX task_relationships_source ON task_relationships (source)")
        execute("CREATE INDEX task_relationships_target ON task_relationships (target)")
    require_relationship_kinds(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
