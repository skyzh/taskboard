"""Store author-created relationships independently of workflow edges."""

from dataclasses import dataclass
from urllib.parse import urlencode


KINDS = ("related_to", "supported_by", "originated_from", "part_of", "depends_on")
# Goal owners manage contributions through the Goal work endpoint only.
CONTRIBUTION = "contributes_to"
GOAL_WORK_SQL = """
    SELECT goal.goal_id, edge.source, CAST(substr(edge.source, 6) AS BIGINT) AS task_id
    FROM goal_outcomes AS goal JOIN task_relationships AS edge
      ON edge.target = COALESCE('task:' || goal.legacy_task_id, 'goal:' || goal.goal_id)
    WHERE edge.kind = 'contributes_to'
"""
FIELDS = {"target_id", "relationship_id", "kind"}
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS task_relationships (
        id INTEGER PRIMARY KEY,
        source TEXT NOT NULL,
        target TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('related_to', 'supported_by')),
        CHECK (source <> target)
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS task_relationships_pair ON task_relationships (
        (CASE WHEN source < target THEN source ELSE target END),
        (CASE WHEN source < target THEN target ELSE source END)
    )""",
    "CREATE INDEX IF NOT EXISTS task_relationships_source ON task_relationships (source)",
    "CREATE INDEX IF NOT EXISTS task_relationships_target ON task_relationships (target)",
)


@dataclass(frozen=True)
class Endpoint:
    project: str
    id: int | str
    key: str
    title: str
    record_kind: str
    editable: bool

    @property
    def identity(self):
        return f"task:{self.id}" if isinstance(self.id, int) else f"goal:{self.id}"

    def public(self, base):
        if isinstance(self.id, str):
            url = f"{base}/reports?" + urlencode({"view": "goals", "goal": self.id})
        elif self.record_kind == "knowledge":
            url = f"{base}/knowledge/{self.key}"
        else:
            url = f"{base}/tickets/{self.key}"
            if self.record_kind == "goal":
                url += "?view=goal"
        return {"id": self.id, "key": self.key, "title": self.title, "url": url,
                "record_kind": self.record_kind}


def ensure_schema(db):
    for statement in SCHEMA:
        db.execute(statement)


def rows(db, identity):
    return db.execute(
        "SELECT * FROM task_relationships WHERE source = ? OR target = ? ORDER BY id", (identity, identity),
    ).fetchall()


def by_id(db, relationship_id, source):
    return db.execute(
        "SELECT * FROM task_relationships WHERE id = ? AND source = ?", (relationship_id, source),
    ).fetchone()


def add(db, source, target, kind):
    return db.execute(
        """INSERT INTO task_relationships (source, target, kind) VALUES (?, ?, ?)
        ON CONFLICT DO NOTHING RETURNING *""", (source, target, kind),
    ).fetchone()


def edit(db, relationship_id, target, kind):
    return db.execute(
        "UPDATE task_relationships SET target = ?, kind = ? WHERE id = ? RETURNING *",
        (target, kind, relationship_id),
    ).fetchone()


def present(row, selected, other, base):
    outgoing = row["source"] == selected.identity
    return {"id": row["id"], "kind": row["kind"], "direction": "outgoing" if outgoing else "incoming",
            "target": other.public(base), "can_edit": outgoing and selected.editable and row["kind"] != CONTRIBUTION}


def creates_cycle(db, source, target):
    return db.execute(
        """WITH RECURSIVE parents(identity) AS (
            SELECT CAST(? AS TEXT)
            UNION
            SELECT links.target FROM task_relationships AS links
            JOIN parents ON parents.identity = links.source WHERE links.kind = 'part_of'
        ) SELECT 1 FROM parents WHERE identity = ?""", (target, source),
    ).fetchone() is not None
