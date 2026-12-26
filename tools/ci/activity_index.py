"""Exercise concurrent staging in a disposable PostgreSQL test database with pg_trgm."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import os
from time import monotonic, sleep

import psycopg

from taskboard_server.activity_candidates import candidates
from taskboard_server.activity_index import NAME, stage
from tasks_storage import postgres_sql


def main():
    from postgres_fixture import disposable_schema

    with ExitStack() as cleanup:
        dsn = disposable_schema(os.environ["TASKBOARD_TEST_POSTGRES_DSN"], cleanup.callback)
        with psycopg.connect(dsn, autocommit=True) as db, psycopg.connect(dsn, autocommit=True) as reader:
            for session in (db, reader):
                session.execute("SET search_path TO " + psycopg.sql.Identifier(
                    session.execute("SELECT current_schema()").fetchone()[0]).as_string(session) + ", public")
            reader.execute("CREATE TABLE events (id integer PRIMARY KEY, note text, action text, context text)")
            reader.execute("""
                INSERT INTO events SELECT i, CASE WHEN i % 5000 = 0 THEN 'MATCHNEEDLE'
                    ELSE 'regular record ' || i END, 'log', '{}' FROM generate_series(1, 30000) i
            """)
            reader.execute("ANALYZE events")
            predicate, args = candidates("matchneedle")
            query = postgres_sql("SELECT id FROM events WHERE true" + predicate + " ORDER BY id DESC", bound=True)
            expected = reader.execute("SELECT id FROM events WHERE note = 'MATCHNEEDLE' ORDER BY id DESC").fetchall()
            assert len(expected) == 6
            with psycopg.connect(dsn, autocommit=True) as observer, ThreadPoolExecutor(1) as pool:
                with reader.transaction():
                    reader.execute("UPDATE events SET note = note WHERE id = 1")
                    build = pool.submit(stage, db, "prebuild")
                    deadline = monotonic() + 10
                    progress = ("SELECT 1 FROM pg_stat_progress_create_index WHERE pid = %s "
                                "AND phase LIKE 'waiting for writers%%'")
                    while not observer.execute(progress, (db.info.backend_pid,)).fetchone():
                        if build.done():
                            build.result()
                        assert monotonic() < deadline, "Concurrent index did not reach the writer wait"
                        sleep(0.05)
                    assert reader.execute(query, args).fetchall() == expected
                    db.cancel()
                    assert isinstance(build.exception(timeout=10), psycopg.errors.QueryCanceled)
            assert stage(db, "prebuild") == "built"
            assert stage(db, "prebuild") == "ready"
            reader.execute("ANALYZE events")
            assert reader.execute(query, args).fetchall() == expected
            plan = reader.execute("EXPLAIN ANALYZE " + query, args).fetchall()
            assert NAME in str(plan), plan
            print("30000 exhaustive rows, 6 candidates, 6 matches.")
            assert stage(db, "undo") == "removed"
            assert stage(db, "undo") == "absent"
            assert reader.execute(query, args).fetchall() == expected
            reader.execute(f"CREATE INDEX {NAME} ON events(note)")
            try:
                stage(db, "undo")
            except ValueError:
                pass
            else:
                raise AssertionError("Removed an unrelated index")
            assert reader.execute("SELECT count(*) FROM pg_indexes WHERE schemaname = current_schema() "
                                  "AND tablename = 'events'").fetchone()[0] == 2


if __name__ == "__main__":
    main()
