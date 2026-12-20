"""Dialect-specific compatibility triggers for existing Taskboard ledgers."""

import tasks_storage


SQLITE_ALIAS_RESERVATION = """
    CREATE TRIGGER IF NOT EXISTS reserve_task_project_alias
    AFTER INSERT ON tasks
    WHEN EXISTS (
        SELECT 1 FROM task_project_aliases
        WHERE project_prefix = NEW.project_prefix AND project_number = NEW.project_number
    )
    BEGIN
        UPDATE tasks SET project_number = (
            SELECT MAX(project_number) + 1 FROM task_project_aliases
            WHERE project_prefix = NEW.project_prefix
        ) WHERE id = NEW.id;
    END
"""

POSTGRES_ALIAS_RESERVATION = """
    CREATE OR REPLACE FUNCTION reserve_task_project_alias() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF EXISTS (
            SELECT 1 FROM task_project_aliases
            WHERE project_prefix = NEW.project_prefix AND project_number = NEW.project_number
        ) THEN
            NEW.project_number := (
                SELECT MAX(project_number) + 1 FROM task_project_aliases
                WHERE project_prefix = NEW.project_prefix
            );
        END IF;
        RETURN NEW;
    END;
    $$
"""


def reserve_aliases(db):
    # A predecessor server computes the next number using the current tasks alone.
    if isinstance(db, tasks_storage.Postgres):
        db.execute(POSTGRES_ALIAS_RESERVATION)
        db.execute(
            """CREATE OR REPLACE TRIGGER reserve_task_project_alias BEFORE INSERT ON tasks
               FOR EACH ROW EXECUTE FUNCTION reserve_task_project_alias()"""
        )
    else:
        db.execute(SQLITE_ALIAS_RESERVATION)


def guard_insert(db, table, name, blocked, message):
    if isinstance(db, tasks_storage.Postgres):
        db.execute(f"""
            CREATE OR REPLACE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF {blocked} THEN
                    RAISE EXCEPTION '{message}' USING ERRCODE = '23514';
                END IF;
                RETURN NEW;
            END;
            $$
        """)
        db.execute(f"""
            CREATE OR REPLACE TRIGGER {name} BEFORE INSERT ON {table}
            FOR EACH ROW EXECUTE FUNCTION {name}()
        """)
    else:
        db.execute(f"""
            CREATE TRIGGER IF NOT EXISTS {name} BEFORE INSERT ON {table}
            WHEN {blocked}
            BEGIN
                SELECT RAISE(ABORT, '{message}');
            END
        """)
