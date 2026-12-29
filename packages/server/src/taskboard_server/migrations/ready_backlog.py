"""Ready backlog episodes keyed by the sender journal's binding and visible project."""

SCHEMA = (
    """CREATE TABLE sender_ready_backlog (
        scope TEXT NOT NULL,
        project TEXT NOT NULL,
        episode BIGINT NOT NULL CHECK (episode > 0),
        active INTEGER NOT NULL CHECK (active IN (0, 1)),
        document BYTEA NOT NULL,
        accepted INTEGER NOT NULL DEFAULT 0 CHECK (accepted IN (0, 1)),
        retry_at DOUBLE PRECISION NOT NULL DEFAULT 0,
        PRIMARY KEY (scope, project)
    )""",
)
