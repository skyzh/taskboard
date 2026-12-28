"""Store author-created relationships independently of workflow edges."""

from dataclasses import dataclass
import json
from urllib.parse import urlencode

from taskboard_server import goal_work


KINDS = ("related_to", "supported_by", "originated_from", "part_of", "depends_on")
# Goal owners manage contributions through the Goal work endpoint only.
CONTRIBUTION = "contributes_to"
FIELDS = {"target_id", "relationship_id", "kind"}
SOURCE_INDEX = "CREATE INDEX IF NOT EXISTS task_relationships_source ON task_relationships (source)"
TARGET_INDEX = "CREATE INDEX IF NOT EXISTS task_relationships_target ON task_relationships (target)"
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
    SOURCE_INDEX,
    TARGET_INDEX,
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


def ensure_schema(db, *, versioned=False):
    for statement in SCHEMA:
        if versioned and statement in (SOURCE_INDEX, TARGET_INDEX):
            continue
        db.execute(statement)


def contributions(db, numbers, goal_id=None):
    """Project the one Goal work set, including ticket-only Goals before first materialization."""
    marks = ", ".join("?" for _ in numbers)
    where = f"work.task_id IN ({marks}) OR goal.legacy_task_id IN ({marks})" if numbers else "goal.goal_id = ?"
    args = (*numbers, *numbers) if numbers else (goal_id,)
    for work, anchor, goal in db.execute(f"""
        SELECT work.task_id, goal.legacy_task_id, goal.goal_id
        FROM {goal_work.source(db)} AS work JOIN goal_outcomes AS goal ON goal.goal_id = work.goal_id
        LEFT JOIN tasks AS anchor ON anchor.id = goal.legacy_task_id
        WHERE ({where}) AND (goal.legacy_task_id IS NULL OR anchor.project_prefix = goal.project)
        ORDER BY work.task_id, goal.goal_id
    """, args):
        yield work, anchor if anchor is not None else goal
    if not numbers:
        return
    # A materialized Goal with no rows is empty, even after an older server unlinked its last ticket.
    for anchor, saved in db.execute("""
        SELECT legacy.task_id, legacy.ticket_ids FROM task_goals AS legacy
        WHERE legacy.retired = 0 AND legacy.ticket_ids <> '[]'
          AND NOT EXISTS (SELECT 1 FROM goal_outcomes WHERE legacy_task_id = legacy.task_id)
        ORDER BY legacy.task_id
    """):
        try:
            ids = json.loads(saved)
        except (TypeError, ValueError):
            continue
        if not isinstance(ids, list) or any(type(i) is not int or i <= 0 for i in ids):
            continue
        for work in dict.fromkeys(ids):
            if work != anchor and (work in numbers or anchor in numbers) and db.execute("""
                SELECT 1 FROM tasks AS t JOIN tasks AS a ON a.id = ? AND a.project_prefix = t.project_prefix
                WHERE t.id = ? AND (t.record_kind IS NULL OR t.record_kind = 'work')
            """, (anchor, work)).fetchone():
                yield work, anchor


def rows(db, identity):
    yield from db.execute(
        "SELECT * FROM task_relationships WHERE (source = ? OR target = ?) AND kind <> 'contributes_to' ORDER BY id", (identity, identity),
    )
    kind, key = identity.split(":", 1)
    numbers = (int(key),) if kind == "task" else ()
    for work, goal in contributions(db, numbers, key):
        source = f"task:{work}"
        target = f"task:{goal}" if isinstance(goal, int) else f"goal:{goal}"
        yield {"id": f"contribution:{source}:{target}", "kind": CONTRIBUTION, "source": source, "target": target}


def has_peer(db, a, b):
    return db.execute("""
        SELECT 1 FROM peer_asks WHERE (task_id = ? AND source_task_id = ?)
        OR (task_id = ? AND source_task_id = ?)
    """, (a, b, b, a)).fetchone() is not None


def wait_advisory(db, source, target):
    import tasks_projects as projects

    a, b = f"task:{source}", f"task:{target}"
    manual = db.execute("""
        SELECT 1 FROM task_relationships WHERE kind <> 'contributes_to'
        AND ((source = ? AND target = ?) OR (source = ? AND target = ?))
    """, (a, b, b, a)).fetchone()
    if manual or has_peer(db, source, target):
        return f"{projects.for_task(db, target)} already appears in Relationships. The wait was saved separately."


def peer_advisory(key):
    return f"{key} is both a peer request and a blocker. One ticket covers both roles."


def by_id(db, relationship_id, source):
    return db.execute(
        "SELECT * FROM task_relationships WHERE id = ? AND source = ? AND kind <> 'contributes_to'", (relationship_id, source),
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
