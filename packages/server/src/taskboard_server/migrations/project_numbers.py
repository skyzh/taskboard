"""Enforce unique project numbers after project seeding and before alias setup."""


def install(db):
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS task_project_number ON tasks (project_prefix, project_number)"
    )
