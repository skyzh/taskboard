"""Private session bootstrap. Never run as part of a ledger migration."""

import tasks_storage


def initialize(db):
    if any(tasks_storage.has_table(db, name) for name in ("tasks", "board_settings", "sessions")):
        raise ValueError("Use a dedicated private session database.")
    # tasks_storage.write serializes PostgreSQL writers on this row.
    db.execute("BEGIN")
    try:
        db.execute("CREATE TABLE IF NOT EXISTS taskboard_writer (id SMALLINT PRIMARY KEY CHECK (id = 1))")
        db.execute("INSERT INTO taskboard_writer VALUES (1) ON CONFLICT (id) DO NOTHING")
        db.execute("""CREATE TABLE IF NOT EXISTS private_sessions (
            audience TEXT NOT NULL, cookie_digest TEXT NOT NULL, token TEXT NOT NULL,
            expires DOUBLE PRECISION NOT NULL, subject TEXT NOT NULL, kind TEXT NOT NULL,
            server_id TEXT, PRIMARY KEY (audience, cookie_digest)
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS session_imports (
            source TEXT PRIMARY KEY, location TEXT NOT NULL, imported INTEGER NOT NULL
        )""")
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
