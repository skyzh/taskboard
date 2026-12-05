"""Signed graphs of saved same-board Sources and Knowledge stages."""

import re

import tasks_core as ledger
import tasks_knowledge as knowledge
import tasks_projects as projects
import tasks_ring1 as ring1
from tasks_queries import maintained_record_scope


NEIGHBOR_LIMIT = 40
GLOBAL_KNOWLEDGE_LIMIT = 60
GLOBAL_TICKET_LIMIT = 60
REFERENCE = r"[A-Z][A-Z0-9]{0,7}-[1-9][0-9]{0,18}"
DIRECT = re.compile(rf"/(?:tickets|knowledge)/({REFERENCE})|/?#knowledge\?entry=({REFERENCE})")
ANCHOR = re.compile(rf"/?#task-({REFERENCE}|[1-9][0-9]{{0,18}})")
ACTIVITY = re.compile(r"/?#event-([1-9][0-9]{0,18})-log")


def node(row, base, *, maintained=False):
    key = projects.row_reference(row)
    kind = "knowledge" if maintained or ledger.is_knowledge(row) else "ticket"
    route = "knowledge" if kind == "knowledge" else "tickets"
    return {"id": key, "type": kind, "title": row["title"], "href": f"{base}/{route}/{key}"}


def source_key(url, base):
    if not url.startswith(base):
        return None
    route = url[len(base):]
    if match := ACTIVITY.fullmatch(route):
        event_id = int(match[1])
        return event_id if event_id <= projects.MAX_ID else None
    if match := DIRECT.fullmatch(route) or ANCHOR.fullmatch(route):
        return next(group for group in match.groups() if group is not None)
    return None


def source_target(db, url, base, principal):
    key = source_key(url, base)
    if isinstance(key, int):
        row = db.execute("SELECT task_id FROM events WHERE id = ?", (key,)).fetchone()
        return row["task_id"] if row is not None else None
    if key is not None:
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
    edges.update(selected_edges(db, neighbors, base, principal, stages))
    center_node = node(center, base)
    visible = {number: center_node, **{key: node(row, base) for key, row in neighbors.items()}}
    return {
        "center": center_node,
        "nodes": [visible[key] for key in neighbors],
        "edges": render_edges(visible, edges),
        "truncated": len(choices) > NEIGHBOR_LIMIT,
    }


def render_edges(visible, edges):
    return [{"from": visible[source]["id"], "to": visible[target]["id"], "type": kind}
            for source, target, kind in sorted(edges) if source in visible and target in visible]


def incoming_sources(db, targets, base, principal, *, sources=None):
    """Find saved direct and Activity links with the indexed reference URL."""
    marks = ", ".join("?" for _ in targets)
    if sources is None:
        scope, params = "", ()
    else:
        source_marks = ", ".join("?" for _ in sources)
        scope, params = f" AND reference.task_id IN ({source_marks})", tuple(sources)
    urls = [(url, target) for target, row in targets.items() for url in source_urls(db, row, base, principal)]
    # The target and source parameters together fit SQLite's 999-variable default.
    for offset in range(0, len(urls), 400):
        batch = urls[offset:offset + 400]
        values = ", ".join("(?, ?)" for _ in batch)
        bindings = tuple(value for pair in batch for value in pair)
        yield from db.execute(f"""
            WITH selected_urls(url, target) AS (VALUES {values})
            SELECT reference.task_id, selected_urls.target FROM selected_urls
            JOIN task_references AS reference ON reference.url = selected_urls.url
            WHERE reference.task_id <> selected_urls.target{scope}
        """, (*bindings, *params))
    yield from db.execute(f"""
        SELECT reference.task_id, events.task_id FROM events
        JOIN task_references AS reference ON reference.url IN (
            ? || '/#event-' || events.id || '-log', ? || '#event-' || events.id || '-log'
        )
        WHERE events.task_id IN ({marks}) AND reference.task_id <> events.task_id{scope}
    """, (base, base, *targets, *params))


def selected_edges(db, records, base, principal, stages):
    if len(records) < 2:
        return set()
    marks = ", ".join("?" for _ in records)
    edges = {(source, target, "source") for source, target in incoming_sources(
        db, records, base, principal, sources=records,
    )}
    edges.update((source, target, "stage") for source, target in db.execute(f"""
        SELECT source_id, entry_id FROM ({stages}) AS stage
        WHERE source_id IN ({marks}) AND entry_id IN ({marks}) AND source_id <> entry_id
    """, (*records, *records)))
    return edges


def outgoing_targets(db, urls, base, principal):
    """Resolve distinct saved keys in batches before selecting visible ticket rows."""
    keys = {source_key(url, base) for url, in urls} - {None}
    event_ids = [key for key in keys if isinstance(key, int)]
    references = set()
    visibility = {}
    for key in keys:
        if isinstance(key, str):
            try:
                project, number = projects.identifier(key)
            except ValueError:
                continue
            if project not in visibility:
                visibility[project] = ring1.visible(db, project, principal)
            if visibility[project]:
                references.add((project, number))
    for offset in range(0, len(event_ids), 400):
        batch = event_ids[offset:offset + 400]
        marks = ", ".join("?" for _ in batch)
        for task_id, in db.execute(f"SELECT task_id FROM events WHERE id IN ({marks})", tuple(batch)):
            yield task_id
    references = sorted(references)
    for offset in range(0, len(references), 400):
        batch = references[offset:offset + 400]
        values = ", ".join("(?, ?)" for _ in batch)
        bindings = tuple(value for pair in batch for value in pair)
        for task_id, in db.execute(f"""
            WITH requested(project, number) AS (VALUES {values})
            SELECT COALESCE(default_ticket.id, project_ticket.id, alias.task_id)
            FROM requested
            LEFT JOIN tasks AS default_ticket ON requested.project = ?
                AND default_ticket.project_prefix = requested.project AND default_ticket.id = requested.number
            LEFT JOIN tasks AS project_ticket ON requested.project <> ?
                AND project_ticket.project_prefix = requested.project AND project_ticket.project_number = requested.number
            LEFT JOIN task_project_aliases AS alias ON alias.project_prefix = requested.project
                AND alias.project_number = requested.number
            WHERE default_ticket.id IS NOT NULL OR project_ticket.id IS NOT NULL OR alias.task_id IS NOT NULL
        """, (*bindings, projects.DEFAULT, projects.DEFAULT)):
            yield task_id


def linked_tickets(db, entries, base, principal, project, stages):
    marks = ", ".join("?" for _ in entries)
    candidates = {source for source, _ in incoming_sources(db, entries, base, principal)}
    urls = db.execute(f"SELECT DISTINCT url FROM task_references WHERE task_id IN ({marks})", tuple(entries))
    candidates.update(outgoing_targets(db, urls, base, principal))
    for source, target in db.execute(f"""
        SELECT source_id, entry_id FROM ({stages}) AS stage
        WHERE source_id IN ({marks}) OR entry_id IN ({marks})
    """, (*entries, *entries)):
        candidates.update((source, target))

    scope, bindings = ring1.visibility(db, "tasks.project_prefix", principal)
    if project is not None:
        scope += " AND tasks.project_prefix = ?"
        bindings = (*bindings, project)
    numbers = sorted(candidates - entries.keys())
    tickets = {}
    if not numbers:
        return tickets
    current = ledger.current_tasks_sql(db, include_knowledge=True)
    maintained = maintained_record_scope(db)
    for offset in range(0, len(numbers), 400):
        batch = numbers[offset:offset + 400]
        marks = ", ".join("?" for _ in batch)
        for row in db.execute(f"""
            {current}
            WHERE tasks.id IN ({marks}) AND NOT {maintained} AND {scope}
            ORDER BY tasks.id LIMIT ?
        """, (*batch, knowledge.DECISION_TAG, *bindings, GLOBAL_TICKET_LIMIT + 1 - len(tickets))):
            tickets[row["id"]] = row
        if len(tickets) > GLOBAL_TICKET_LIMIT:
            break
    return tickets


def global_relationships(db, maintained, base, principal, *, project=None):
    entries = {row["id"]: row for row in maintained[:GLOBAL_KNOWLEDGE_LIMIT]}
    if not entries:
        return {"nodes": [], "edges": [], "truncated": False}
    stages = knowledge.stage_rows(db)
    tickets = linked_tickets(db, entries, base, principal, project, stages)
    records = {**entries, **dict(list(tickets.items())[:GLOBAL_TICKET_LIMIT])}
    visible = {number: node(row, base, maintained=number in entries) for number, row in records.items()}
    return {
        "nodes": list(visible.values()),
        "edges": render_edges(visible, selected_edges(db, records, base, principal, stages)),
        "truncated": len(maintained) > GLOBAL_KNOWLEDGE_LIMIT or len(tickets) > GLOBAL_TICKET_LIMIT,
    }
