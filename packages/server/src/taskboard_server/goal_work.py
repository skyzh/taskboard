"""Select the Goal work store inside the caller's read snapshot or locked write."""

import tasks_storage as storage


RELATIONSHIP_REVISION = "0020_goal_relationships"
LEGACY_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS goal_outcome_work (
        goal_id TEXT NOT NULL REFERENCES goal_outcomes (goal_id),
        task_id BIGINT NOT NULL REFERENCES tasks (id),
        PRIMARY KEY (goal_id, task_id)
    )""",
    "CREATE INDEX IF NOT EXISTS goal_outcome_work_ticket ON goal_outcome_work (task_id, goal_id)",
)
# A ticket-backed Goal retains its ticket endpoint, including after conversion.
TARGET = "COALESCE('task:' || goal.legacy_task_id, 'goal:' || goal.goal_id)"
WORK = f"""(
    SELECT goal.goal_id, CAST(substr(edge.source, 6) AS BIGINT) AS task_id
    FROM goal_outcomes AS goal JOIN task_relationships AS edge ON edge.target = {TARGET}
    WHERE edge.kind = 'contributes_to'
)"""


def uses_relationships(db):
    # The usual 0019 path needs only a table lookup. A missing table alone never opts in.
    if storage.has_table(db, "goal_outcome_work") or not storage.has_table(db, storage.SCHEMA_REVISION_TABLE):
        return False
    row = db.execute(f"SELECT version_num FROM {storage.SCHEMA_REVISION_TABLE}").fetchone()
    return row is not None and row[0] == RELATIONSHIP_REVISION


def source(db):
    return WORK if uses_relationships(db) else "goal_outcome_work"


def selection(db):
    return f"SELECT task_id FROM {source(db)} AS work WHERE goal_id = ?"


def change(db, goal_id, task_id, change):
    if uses_relationships(db):
        target = db.execute(f"SELECT {TARGET} FROM goal_outcomes AS goal WHERE goal_id = ?", (goal_id,)).fetchone()
        if target is None:
            raise ValueError("Choose an existing Goal.")
        statement = (
            "INSERT INTO task_relationships (source, target, kind) VALUES (?, ?, 'contributes_to') "
            "ON CONFLICT (source, target) WHERE kind = 'contributes_to' DO NOTHING"
            if change == "link" else
            "DELETE FROM task_relationships WHERE source = ? AND target = ? AND kind = 'contributes_to'"
        )
        return bool(db.execute(statement, (f"task:{task_id}", target[0])).rowcount)
    if change == "link":
        result = db.execute("""
            INSERT INTO goal_outcome_work (goal_id, task_id) VALUES (?, ?)
            ON CONFLICT (goal_id, task_id) DO NOTHING
        """, (goal_id, task_id))
    else:
        result = db.execute(
            "DELETE FROM goal_outcome_work WHERE goal_id = ? AND task_id = ?", (goal_id, task_id),
        )
    return bool(result.rowcount)
