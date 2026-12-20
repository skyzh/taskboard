"""Install and verify the binding between a recurring review and its target Goal."""

from sqlalchemy import inspect, text

from taskboard_server.migrations.checklist import tokens
from taskboard_server.review_binding import NATIVE, RECEIPT
from tasks_storage import postgres_sql


SCHEMA = """
    CREATE TABLE goal_recurring_review_imports (
        definition_id BIGINT PRIMARY KEY NOT NULL REFERENCES recurring_definitions (id),
        goal_id TEXT NOT NULL REFERENCES goal_outcomes (goal_id)
    )
"""
INVALID = "Invalid goal_recurring_review_imports storage. Restore a verified backup."


def sqlite_present(connection):
    rows = connection.exec_driver_sql("""
        SELECT type, sql FROM main.sqlite_schema WHERE lower(name) = 'goal_recurring_review_imports'
    """).all()
    if not rows:
        return False
    if len(rows) != 1 or rows[0][0] != "table" or tokens(rows[0][1] or "") != tokens(SCHEMA):
        raise ValueError(INVALID)
    if any(row[2] and row[3] == "c" for row in connection.exec_driver_sql("PRAGMA main.index_list(goal_recurring_review_imports)")):
        raise ValueError(INVALID)
    return True


def postgres_present(connection):
    kind = connection.exec_driver_sql("""
        SELECT relkind FROM pg_class WHERE relnamespace = current_schema()::regnamespace AND relname = 'goal_recurring_review_imports'
    """).scalar()
    if kind is None:
        return False
    if kind != "r":
        raise ValueError(INVALID)
    columns = connection.exec_driver_sql("""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull, atthasdef OR attidentity <> ''
        FROM pg_attribute WHERE attrelid = 'goal_recurring_review_imports'::regclass
          AND attnum > 0 AND NOT attisdropped ORDER BY attnum
    """).all()
    if columns != [("definition_id", "bigint", True, False), ("goal_id", "text", True, False)]:
        raise ValueError(INVALID)
    constraints = connection.exec_driver_sql("""
        SELECT pg_get_constraintdef(oid) FROM pg_constraint
        WHERE conrelid = 'goal_recurring_review_imports'::regclass AND contype <> 'n'
    """).scalars()
    if sorted(constraints) != [
        "FOREIGN KEY (definition_id) REFERENCES recurring_definitions(id)",
        "FOREIGN KEY (goal_id) REFERENCES goal_outcomes(goal_id)",
        "PRIMARY KEY (definition_id)",
    ]:
        raise ValueError(INVALID)
    if connection.execute(text("""
        SELECT 1 FROM pg_index WHERE indrelid = 'goal_recurring_review_imports'::regclass
          AND (NOT indisvalid OR (indisunique AND NOT indisprimary))
    """)).first():
        raise ValueError(INVALID)
    return True


def present(connection):
    sqlite = connection.dialect.name == "sqlite"
    exists = sqlite_present(connection) if sqlite else postgres_present(connection)
    catalog = inspect(connection)
    # Older layouts may have no recurring runs table. Never infer a lost binding.
    if not exists or not connection.exec_driver_sql("SELECT 1 FROM goal_recurring_review_imports LIMIT 1").first():
        if catalog.has_table("goal_outcome_runs") and connection.execute(text(
            f"SELECT 1 FROM goal_outcome_runs AS native WHERE NOT ({NATIVE}) LIMIT 1"
        )).first():
            raise ValueError(INVALID)
        return exists
    if not catalog.has_table("recurring_review_runs"):
        raise ValueError(INVALID)
    if connection.execute(text("""
        SELECT 1 FROM goal_recurring_review_imports AS mapping
        LEFT JOIN recurring_definitions AS d ON d.id = mapping.definition_id
        LEFT JOIN goal_outcomes AS g ON g.goal_id = mapping.goal_id
        WHERE d.id IS NULL OR g.goal_id IS NULL OR NOT EXISTS (
            SELECT 1 FROM goal_outcome_runs AS native WHERE native.goal_id = mapping.goal_id
              AND native.key LIKE 'recurring-review:R-' || mapping.definition_id || ':%'
        ) LIMIT 1
    """)).first():
        raise ValueError(INVALID)
    receipt = RECEIPT if sqlite else postgres_sql(RECEIPT)
    if connection.execute(text(f"""
        SELECT 1 FROM goal_outcome_runs AS native
        WHERE NOT ({NATIVE}) AND NOT EXISTS ({receipt}) LIMIT 1
    """)).first():
        raise ValueError(INVALID)
    return True


def install(connection):
    catalog = inspect(connection)
    if not catalog.has_table("recurring_definitions") or not catalog.has_table("goal_outcomes"):
        raise ValueError(INVALID)
    connection.exec_driver_sql(SCHEMA)
