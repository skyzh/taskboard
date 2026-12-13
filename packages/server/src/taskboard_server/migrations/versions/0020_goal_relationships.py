"""Store Goal work as directed ticket relationships."""

from alembic import op

from taskboard_server.migrate import require_goal_relationships
from taskboard_server.migration_adapter import MigrationAdapter
from taskboard_server.migrations.goal_relationships import migrate_legacy, migrate_links

revision = "0020_goal_relationships"
down_revision = "0019_attention_wait_links"
branch_labels = None
depends_on = None

KINDS = ("related_to", "supported_by", "originated_from", "part_of", "depends_on", "contributes_to")


def upgrade():
    connection = op.get_bind()
    execute = connection.exec_driver_sql
    db = MigrationAdapter(connection)
    if connection.dialect.name == "postgresql":
        execute("ALTER TABLE task_relationships DROP CONSTRAINT task_relationships_kind_check")
        execute(f"ALTER TABLE task_relationships ADD CHECK (kind IN {KINDS})")
        execute("DROP INDEX task_relationships_pair")
        execute("DROP INDEX IF EXISTS goal_contributions")
    else:
        # Preserve the high water mark even if the highest relationship ID was deleted.
        sequence = execute("SELECT seq FROM sqlite_sequence WHERE name = 'task_relationships'").scalar()
        execute("ALTER TABLE task_relationships RENAME TO previous_relationships")
        execute(f"""CREATE TABLE task_relationships (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            target TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN {KINDS}),
            CHECK (source <> target)
        )""")
        execute("""INSERT INTO task_relationships (id, source, target, kind)
                   SELECT id, source, target, kind FROM previous_relationships""")
        execute("DROP TABLE previous_relationships")
        if sequence is not None:
            db.execute("UPDATE sqlite_sequence SET seq = :seq WHERE name = 'task_relationships'", {"seq": sequence})
        execute("CREATE INDEX task_relationships_source ON task_relationships (source)")
        execute("CREATE INDEX task_relationships_target ON task_relationships (target)")

    # Independent manual semantics (e.g. depends_on) may already exist for a contributor.
    execute("""CREATE UNIQUE INDEX task_relationships_pair ON task_relationships (
        (CASE WHEN source < target THEN source ELSE target END),
        (CASE WHEN source < target THEN target ELSE source END)
    ) WHERE kind <> 'contributes_to'""")
    execute("CREATE UNIQUE INDEX goal_contributions ON task_relationships (source, target) WHERE kind = 'contributes_to'")
    tables = db.catalog().get_table_names()
    if "goal_outcome_work" in tables:
        migrate_links(db, db)
        execute("DROP TABLE goal_outcome_work")
    if "task_goals" in tables and "goal_outcomes" in tables:
        migrate_legacy(db)
    require_goal_relationships(connection)


def downgrade():
    raise RuntimeError("Restore a pre-upgrade backup to return to the previous schema.")
