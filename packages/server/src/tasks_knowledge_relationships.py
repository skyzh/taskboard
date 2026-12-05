"""A signed one-hop view of saved same-board Sources and Knowledge stages."""

import re

import tasks_core as ledger
import tasks_knowledge as knowledge
import tasks_projects as projects
import tasks_ring1 as ring1


NEIGHBOR_LIMIT = 40
REFERENCE = r"[A-Z][A-Z0-9]{0,7}-[1-9][0-9]{0,18}"
DIRECT = re.compile(rf"/(?:tickets|knowledge)/({REFERENCE})|/?#knowledge\?entry=({REFERENCE})")
ANCHOR = re.compile(rf"/?#task-({REFERENCE}|[1-9][0-9]{{0,18}})")
ACTIVITY = re.compile(r"/?#event-([1-9][0-9]{0,18})-log")


def node(row, base):
    key = projects.row_reference(row)
    kind = "knowledge" if ledger.is_knowledge(row) else "ticket"
    route = "knowledge" if kind == "knowledge" else "tickets"
    return {"id": key, "type": kind, "title": row["title"], "href": f"{base}/{route}/{key}"}


def source_target(db, url, base, principal):
    if not url.startswith(base):
        return None
    route = url[len(base):]
    if match := ACTIVITY.fullmatch(route):
        event_id = int(match[1])
        if event_id > projects.MAX_ID:
            return None
        row = db.execute("SELECT task_id FROM events WHERE id = ?", (event_id,)).fetchone()
        return row["task_id"] if row is not None else None
    if match := DIRECT.fullmatch(route) or ANCHOR.fullmatch(route):
        key = next(group for group in match.groups() if group is not None)
        try:
            project, _ = projects.identifier(key)
            if ring1.visible(db, project, principal):
                return projects.resolve(db, key)
        except (LookupError, ValueError):
            return None
    return None


def source_urls(db, center, base, principal):
    aliases = db.execute("""
        SELECT project_prefix, project_number FROM task_project_aliases WHERE task_id = ?
    """, (center["id"],))
    keys = [(projects.row_reference(center), projects.anchor(center))]
    for project, number in aliases:
        if ring1.visible(db, project, principal):
            key = f"{project}-{number}"
            keys.append((key, number if project == projects.DEFAULT else key))
    return tuple(dict.fromkeys(
        url for key, anchor in keys for url in (
            f"{base}/tickets/{key}", f"{base}/knowledge/{key}",
            f"{base}/#knowledge?entry={key}", f"{base}#knowledge?entry={key}",
            f"{base}/#task-{anchor}", f"{base}#task-{anchor}",
            f"{base}/#task-{key}", f"{base}#task-{key}",
        )
    ))


def relationships(db, center, base, principal, *, project=None):
    number = center["id"]
    scope, bindings = ring1.visibility(db, "neighbor.project_prefix", principal)
    if project is not None:
        scope += " AND neighbor.project_prefix = ?"
        bindings = (*bindings, project)
    choices = {}
    edges = set()

    def add(query, parameters, kind, *, outgoing):
        for row in db.execute(f"""
            SELECT neighbor.id, neighbor.project_prefix, neighbor.project_number, neighbor.title, neighbor.record_kind
            FROM tasks AS neighbor
            JOIN ({query}) AS linked ON linked.task_id = neighbor.id
            WHERE neighbor.id <> ? AND {scope}
            GROUP BY neighbor.id ORDER BY neighbor.id LIMIT ?
        """, (*parameters, number, *bindings, NEIGHBOR_LIMIT + 1)):
            choices[row["id"]] = row
            source, target = (number, row["id"]) if outgoing else (row["id"], number)
            edges.add((source, target, kind))

    outgoing = {
        target for url, in db.execute("SELECT url FROM task_references WHERE task_id = ?", (number,))
        if (target := source_target(db, url, base, principal)) is not None
    }
    if outgoing:
        marks = ", ".join("?" for _ in outgoing)
        add(f"SELECT id AS task_id FROM tasks WHERE id IN ({marks})", tuple(sorted(outgoing)), "source", outgoing=True)
    urls = source_urls(db, center, base, principal)
    marks = ", ".join("?" for _ in urls)
    add(f"SELECT task_id FROM task_references WHERE url IN ({marks})", urls, "source", outgoing=False)
    add("""
        SELECT reference.task_id FROM events
        JOIN task_references AS reference ON reference.url IN (
            ? || '/#event-' || events.id || '-log', ? || '#event-' || events.id || '-log'
        )
        WHERE events.task_id = ?
    """, (base, base, number), "source", outgoing=False)
    stages = knowledge.stage_rows(db)
    add(f"SELECT entry_id AS task_id FROM ({stages}) AS stage WHERE source_id = ?", (number,), "stage", outgoing=True)
    add(f"SELECT source_id AS task_id FROM ({stages}) AS stage WHERE entry_id = ?", (number,), "stage", outgoing=False)

    neighbors = dict(sorted(choices.items())[:NEIGHBOR_LIMIT])
    if len(neighbors) > 1:
        marks = ", ".join("?" for _ in neighbors)
        urls = [(url, target) for target, row in neighbors.items() for url in source_urls(db, row, base, principal)]
        # Keep each VALUES table below SQLite's 999-variable default, including the node IDs.
        for offset in range(0, len(urls), 400):
            batch = urls[offset:offset + 400]
            values = ", ".join("(?, ?)" for _ in batch)
            params = tuple(value for pair in batch for value in pair)
            for source, target in db.execute(f"""
                WITH selected_urls(url, target) AS (VALUES {values})
                SELECT reference.task_id, selected_urls.target FROM selected_urls
                JOIN task_references AS reference ON reference.url = selected_urls.url
                WHERE reference.task_id IN ({marks}) AND reference.task_id <> selected_urls.target
            """, (*params, *neighbors)):
                edges.add((source, target, "source"))
        for source, target in db.execute(f"""
            SELECT reference.task_id, events.task_id FROM events
            JOIN task_references AS reference ON reference.url IN (
                ? || '/#event-' || events.id || '-log', ? || '#event-' || events.id || '-log'
            )
            WHERE events.task_id IN ({marks}) AND reference.task_id IN ({marks}) AND reference.task_id <> events.task_id
        """, (base, base, *neighbors, *neighbors)):
            edges.add((source, target, "source"))
        for source, target in db.execute(f"""
            SELECT source_id, entry_id FROM ({stages}) AS stage
            WHERE source_id IN ({marks}) AND entry_id IN ({marks}) AND source_id <> entry_id
        """, (*neighbors, *neighbors)):
            edges.add((source, target, "stage"))
    center_node = node(center, base)
    visible = {number: center_node, **{key: node(row, base) for key, row in neighbors.items()}}
    return {
        "center": center_node,
        "nodes": [visible[key] for key in neighbors],
        "edges": [{"from": visible[source]["id"], "to": visible[target]["id"], "type": kind}
                  for source, target, kind in sorted(edges) if source in visible and target in visible],
        "truncated": len(choices) > NEIGHBOR_LIMIT,
    }
