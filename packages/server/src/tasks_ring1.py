"""Access checks for private projects and their inherited records."""

import tasks_storage

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS project_ring1 (
        project TEXT PRIMARY KEY REFERENCES projects (prefix),
        revision BIGINT NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS project_ring1_members (
        project TEXT NOT NULL REFERENCES project_ring1 (project),
        principal TEXT NOT NULL,
        PRIMARY KEY (project, principal)
    )""",
    """CREATE TABLE IF NOT EXISTS project_dri_removals (
        project TEXT NOT NULL REFERENCES projects (prefix),
        principal TEXT NOT NULL,
        preview TEXT NOT NULL,
        receipt TEXT NOT NULL,
        PRIMARY KEY (project, principal)
    )""",
)


def ensure_schema(db):
    for statement in SCHEMA:
        db.execute(statement)


def mark_private(db, project, principals):
    db.execute("INSERT INTO project_ring1 (project) VALUES (?)", (project,))
    for principal in dict.fromkeys(principals):
        set_member(db, project, principal, True)


def private(db, project):
    return tasks_storage.has_table(db, "project_ring1") and db.execute(
        "SELECT 1 FROM project_ring1 WHERE project = ?", (project,),
    ).fetchone() is not None


def crosses_private_boundary(db, project, related):
    """Two distinct projects cannot share records if either is private."""
    return project != related and (private(db, project) or private(db, related))


def visibility(db, column, principal):
    """Filter a qualified, caller-supplied project column before counting or paging."""
    if not tasks_storage.has_table(db, "project_ring1"):
        return "1 = 1", ()
    removals = principal is not None and tasks_storage.has_table(db, "project_dri_removals")
    return _scope(column, "?", removals), (principal, principal) if removals else (principal,)


def principal_column_visibility(db, column, principal):
    """Use qualified project and principal columns from the same row."""
    if not tasks_storage.has_table(db, "project_ring1"):
        return "1 = 1"
    return _scope(column, principal, tasks_storage.has_table(db, "project_dri_removals"))


def _scope(column, principal, removals):
    scope = f"""NOT EXISTS (
        SELECT 1 FROM project_ring1 AS restricted
        WHERE restricted.project = {column}
          AND NOT EXISTS (
              SELECT 1 FROM project_ring1_members AS membership
              WHERE membership.project = restricted.project AND membership.principal = {principal}
          )
    )"""
    if removals:
        scope += f""" AND NOT EXISTS (
            SELECT 1 FROM project_dri_removals AS removal
            WHERE removal.project = {column} AND removal.principal = {principal}
        )"""
    return scope


def dri_removed(db, project, principal):
    return tasks_storage.has_table(db, "project_dri_removals") and db.execute(
        "SELECT 1 FROM project_dri_removals WHERE project = ? AND principal = ?", (project, principal),
    ).fetchone() is not None


def visible(db, project, principal):
    if not tasks_storage.has_table(db, "project_ring1"):
        return True
    scope, args = visibility(db, "projects.prefix", principal)
    return db.execute(
        f"SELECT 1 FROM projects WHERE prefix = ? AND {scope}", (project, *args),
    ).fetchone() is not None


def members(db, project):
    return {row["principal"] for row in db.execute(
        "SELECT principal FROM project_ring1_members WHERE project = ?", (project,),
    )}


def membership_history(db, project):
    return [dict(row) for row in db.execute(
        """SELECT actor, operation, substr(record_id, ?) AS principal, at
           FROM audit_events WHERE record_type = 'ring1-member' AND record_id LIKE ?
           ORDER BY id DESC LIMIT 100""", (len(project) + 2, project + ":%"),
    )]


def set_member(db, project, principal, allowed):
    if allowed:
        return db.execute(
            """INSERT INTO project_ring1_members (project, principal) VALUES (?, ?)
               ON CONFLICT (project, principal) DO NOTHING""", (project, principal),
        ).rowcount > 0
    return db.execute(
        "DELETE FROM project_ring1_members WHERE project = ? AND principal = ?", (project, principal),
    ).rowcount > 0


def bump_revision(db, project):
    if not project or not tasks_storage.has_table(db, "project_ring1"):
        return False
    return db.execute(
        "UPDATE project_ring1 SET revision = revision + 1 WHERE project = ?", (project,),
    ).rowcount > 0


def revisions(db, principal):
    if principal is None or not tasks_storage.has_table(db, "project_ring1"):
        return []
    return [tuple(row) for row in db.execute(
        """SELECT project_ring1.project, project_ring1.revision FROM project_ring1
           JOIN project_ring1_members AS membership ON membership.project = project_ring1.project
           WHERE membership.principal = ? ORDER BY project_ring1.project""", (principal,),
    )]
