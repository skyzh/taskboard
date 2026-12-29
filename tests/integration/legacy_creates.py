"""Historical receipt layout for synthetic 0025 through 0027 ledgers."""

TABLE = """CREATE TABLE IF NOT EXISTS ticket_create_receipts (
    actor TEXT NOT NULL, key_digest TEXT NOT NULL, payload_digest TEXT NOT NULL,
    task_id BIGINT NOT NULL REFERENCES tasks(id), ticket_key TEXT NOT NULL, receipt TEXT NOT NULL,
    PRIMARY KEY (actor, key_digest)
)"""
