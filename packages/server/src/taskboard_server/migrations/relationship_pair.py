"""Install the manual pair key before Goal migration can write relationships."""

from taskboard_server import goal_work


PAIR_INDEX = """CREATE UNIQUE INDEX IF NOT EXISTS task_relationships_pair ON task_relationships (
        (CASE WHEN source < target THEN source ELSE target END),
        (CASE WHEN source < target THEN target ELSE source END)
    )"""


def install(db):
    # Converted stores already require a partial key and separate directed contributions.
    if not goal_work.uses_relationships(db):
        db.execute(PAIR_INDEX)
