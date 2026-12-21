"""Adopt explicit links and their suppression records in one transaction."""

from sqlalchemy import inspect

from tasks_storage import postgres_ddl
import watches


TABLES = {
    "task_references": (watches.REFERENCE_SCHEMA, ["task_id", "url", "label", "icon"]),
    "task_link_exclusions": (watches.LINK_EXCLUSIONS_SCHEMA, ["task_id", "kind", "target"]),
}


def conflicting_exclusion_key(connection):
    """A unique key must allow multiple targets per ticket and kind."""
    if connection.dialect.name == "sqlite":
        return connection.exec_driver_sql("""
            SELECT 1 FROM pragma_index_list('task_link_exclusions') AS i
            WHERE i."unique" AND (
                SELECT count(DISTINCT c.name) FROM pragma_index_xinfo(i.name) AS c
                WHERE c."key" AND c.coll = 'BINARY' AND c.name IN ('task_id', 'kind', 'target')
            ) < 3
        """).first()
    return connection.exec_driver_sql("""
        SELECT 1 FROM pg_index AS i
        WHERE i.indrelid = to_regclass('task_link_exclusions') AND i.indisunique AND (
            NOT i.indimmediate OR (
                SELECT count(DISTINCT a.attname)
                FROM unnest(i.indkey) WITH ORDINALITY AS k(num, pos)
                JOIN pg_attribute AS a ON a.attrelid = i.indrelid AND a.attnum = k.num
                WHERE k.pos <= i.indnkeyatts AND a.attname IN ('task_id', 'kind', 'target')
            ) < 3
        )
    """).first()


def layout(connection, *, fresh=False):
    """Return whether the existing reference table needs the nullable icon."""
    catalog = inspect(connection)
    tables = set(catalog.get_table_names())
    sqlite = connection.dialect.name == "sqlite"
    add_icon = False
    for name, (_, expected) in TABLES.items():
        invalid = f"Invalid {name}. Stop for operator review. Preserve existing links and exclusions."
        if sqlite:
            if connection.exec_driver_sql(
                "SELECT 1 FROM temp.sqlite_schema WHERE name = ? COLLATE NOCASE", (name,)
            ).first():
                raise ValueError(invalid)
        elif connection.exec_driver_sql("""
            SELECT 1 FROM pg_class WHERE oid = to_regclass(%s)
            AND (relnamespace <> current_schema()::regnamespace OR relkind <> 'r' OR relpersistence <> 'p')
        """, (name,)).first():
            raise ValueError(invalid)
        if name not in tables:
            if fresh:
                continue
            raise ValueError(f"Missing {name}. Stop for operator review and restore a verified backup.")
        columns = catalog.get_columns(name)
        names = [column["name"] for column in columns]
        if name == "task_references" and names == expected[:-1]:
            add_icon = True
        elif names != expected:
            raise ValueError(invalid)
        for column in columns:
            field = column["name"]
            kind = ("INTEGER" if sqlite else "BIGINT") if field == "task_id" else "TEXT"
            if (str(column["type"]) != kind or column["nullable"] != (field == "icon")
                    or column["default"] is not None or "computed" in column or "identity" in column):
                raise ValueError(invalid)
        key = names[:2] if name == "task_references" else names
        if catalog.get_pk_constraint(name)["constrained_columns"] != key:
            raise ValueError(invalid)
        foreign = catalog.get_foreign_keys(name)
        if (len(foreign) != 1 or foreign[0]["constrained_columns"] != ["task_id"]
                or foreign[0]["referred_table"] != "tasks" or foreign[0]["referred_columns"] != ["id"]
                or foreign[0]["referred_schema"] is not None or foreign[0]["options"]):
            raise ValueError(invalid)
        if sqlite:
            if connection.exec_driver_sql(f"PRAGMA main.foreign_key_check({name})").first():
                raise ValueError(invalid)
            checks = ["typeof(task_id) <> 'integer'"]
            for field in names[1:]:
                allowed = "'text','null'" if field == "icon" else "'text'"
                checks.append(f"typeof({field}) NOT IN ({allowed})")
            if connection.exec_driver_sql(f"SELECT 1 FROM {name} WHERE " + " OR ".join(checks) + " LIMIT 1").first():
                raise ValueError(invalid)
        if name == "task_link_exclusions":
            if conflicting_exclusion_key(connection):
                raise ValueError(f"Conflicting unique key. {invalid}")
            rows = connection.exec_driver_sql("SELECT kind, target FROM task_link_exclusions")
            if not all(watches.valid_exclusion(kind, target) for kind, target in rows):
                raise ValueError(invalid)
    return add_icon


def install(connection, *, fresh, add_icon):
    if fresh:
        for ddl, _ in TABLES.values():
            connection.exec_driver_sql(postgres_ddl(ddl) if connection.dialect.name == "postgresql" else ddl)
    elif add_icon:
        connection.exec_driver_sql("ALTER TABLE task_references ADD COLUMN icon TEXT")
