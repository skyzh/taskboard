"""Persistent built-in watcher profiles. Configuration grants execution, never a stored profile."""

from uuid import NAMESPACE_URL, uuid5

import tasks_projects as projects
import tasks_ring1 as ring1


SERVER = str(uuid5(NAMESPACE_URL, "taskboard:built-in-watchers"))
NAMES = {
    "github-events": "GitHub", "stamp-reviews": "Stamp",
    "jira-events": "Jira", "pagerduty-events": "PagerDuty",
}


def key(project, extension):
    return f"watcher:{project}:{extension}"


def eligible(db, project, principal):
    return (not projects.archived_at(db, project) and not ring1.dri_removed(db, project, principal)
            and ring1.visible(db, project, principal))


def resolve(db, project, extension):
    """Called inside the configured effect's write transaction, after source matching."""
    principal = key(project, extension)
    if not eligible(db, project, principal):
        return None
    return register(db, project, extension)


def register(db, project, extension):
    """Provision a profile without granting membership or a credential."""
    principal = key(project, extension)
    subject = str(uuid5(NAMESPACE_URL, principal))
    db.execute("""
        INSERT INTO board_principals (server_id, kind, subject, ledger_key, username, name, role)
        VALUES (?, 'agent', ?, ?, ?, ?, 'Watcher') ON CONFLICT (ledger_key) DO NOTHING
    """, (SERVER, subject, principal, f"{extension}-{project}", f"{NAMES[extension]} watcher ({project})"))
    row = db.execute("SELECT server_id, kind, subject FROM board_principals WHERE ledger_key = ?",
                     (principal,)).fetchone()
    if tuple(row) != (SERVER, "agent", subject):
        raise ValueError("The configured watcher identity is already in use.")
    return principal

def configured(project, settings):
    return {key(project, name): name for name in settings.get(project, {}) if name in NAMES}


def profiles(db, project):
    return db.execute("""
        SELECT ledger_key, kind, name, username, subject, NULL AS local_project
        FROM board_principals WHERE server_id = ? AND ledger_key LIKE ? ORDER BY ledger_key
    """, (SERVER, f"watcher:{project}:%"))
