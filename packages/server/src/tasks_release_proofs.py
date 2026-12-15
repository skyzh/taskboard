"""Collect PR evidence only from the existing authorized refresh."""

from taskboard_server import watcher_identity
import tasks_extensions as extensions
import tasks_github as github
import tasks_ring1 as ring1
import tasks_storage as storage


def watched(db, source, item, linked, scope):
    if item.kind != "pull" or not linked or not storage.has_table(db, "github_release_proofs"):
        return set()
    allowed = set()
    for project in set(linked.values()):
        rule = scope[project].get(extensions.EVENTS)
        if (rule and rule.merge is None and rule.repository == github.repository(item)
                and not ring1.private(db, project)
                and watcher_identity.eligible(db, project, watcher_identity.key(project, extensions.EVENTS))):
            allowed.add(project)
    if not allowed:
        return set()
    rows = db.execute("""
        SELECT task_id, condition, generation FROM github_release_watches
        WHERE source_id = ?
    """, (source,))
    return {(linked[r["task_id"]], r["task_id"], r["condition"], r["generation"])
            for r in rows if linked.get(r["task_id"]) in allowed}


def capture(db, source, item, metadata, before, current, scope):
    if not before:
        return
    _, commit, merged = github.snapshot(item, metadata)
    if not commit:
        return
    marker = github._release_proof(source, item, metadata, merged)
    if not marker:
        return
    for project, task, condition, generation in before & watched(db, source, item, current, scope):
        db.execute("""
            INSERT INTO github_release_proofs
                (project, source_id, task_id, condition, generation, target, base_ref,
                 merge_commit, merged_at, accepted_at)
            VALUES (?, ?, ?, ?, ?, ?, 'main', ?, ?, ?)
            ON CONFLICT (project, source_id, generation, merge_commit, merged_at) DO NOTHING
        """, (project, source, task, condition, generation, item.url, commit, merged, marker["checked_at"]))


def receipts(db, project, batch, marks):
    return db.execute(f"""
        SELECT p.* FROM github_release_proofs p
        JOIN github_release_watches w ON w.task_id = p.task_id AND w.source_id = p.source_id
            AND w.condition = p.condition AND w.generation = p.generation
        JOIN tasks t ON t.id = p.task_id AND t.project_prefix = p.project
        WHERE p.project = ? AND p.source_id IN ({marks})
    """, (project, *batch))
