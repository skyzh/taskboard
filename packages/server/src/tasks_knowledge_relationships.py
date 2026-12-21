"""Graphs of visible Knowledge content, saved references and stages."""

from collections import defaultdict
import re
from urllib.parse import parse_qs, urlsplit

import tasks_activity_deletions as activity_deletions
import tasks_core as ledger
import watches
import tasks_decision_edits as decision_edits
import tasks_knowledge as knowledge
import tasks_projects as projects
import tasks_references as references
import tasks_ring1 as ring1
from tasks_relationships import contributions, CONTRIBUTION
from tasks_queries import maintained_record_scope


NEIGHBOR_LIMIT = 40
GLOBAL_KNOWLEDGE_LIMIT = 60
GLOBAL_TICKET_LIMIT = 60
NUMBER = r"[1-9][0-9]{0,18}"
REFERENCE = rf"(?:[A-Z][A-Z0-9]{{0,7}}-)?{NUMBER}"
DIRECT = re.compile(rf"/(?:tickets|knowledge)/({REFERENCE})", re.IGNORECASE)
ANCHOR = re.compile(rf"task-({REFERENCE})", re.IGNORECASE)
ACTIVITY = re.compile(rf"event-({NUMBER})-log")
ACTIVITY_PATH = re.compile(rf"/activity/events/({NUMBER})")
CONTENT_TOKEN = re.compile(
    rf"(?P<fragment>(?<![\w/#-])#(?:knowledge\?entry={REFERENCE}|event-{NUMBER}-log))(?![\w/-])"
    rf"|{references.TOKEN.pattern}",
    re.IGNORECASE,
)
QUERY_BATCH = 400


def node(row, base, *, maintained=False):
    key = projects.row_reference(row)
    kind = "knowledge" if maintained or ledger.is_knowledge(row) else "ticket"
    route = "knowledge" if kind == "knowledge" else "tickets"
    return {"id": key, "type": kind, "title": row["title"], "href": f"{base}/{route}/{key}"}


def source_key(url, base):
    if not url.startswith(base):
        return None
    route = url[len(base):]
    if not route.startswith(("/", "#")) or route.startswith("//"):
        return None
    parts = urlsplit(route)
    path = parts.path.rstrip("/")
    fragment, _, fragment_query = parts.fragment.partition("?")
    if match := DIRECT.fullmatch(path):
        return match[1].upper()
    if (not path and fragment == "knowledge") or path == "/knowledge":
        entry = parse_qs(fragment_query if fragment == "knowledge" else parts.query).get("entry", [])
        if len(entry) == 1 and re.fullmatch(REFERENCE, entry[0], re.IGNORECASE):
            return entry[0].upper()
    if not path and (match := ANCHOR.fullmatch(fragment)):
        return match[1].upper()
    if match := ACTIVITY_PATH.fullmatch(path) or (not path and ACTIVITY.fullmatch(fragment)):
        event_id = int(match[1])
        return event_id if event_id <= projects.MAX_ID else None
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


def supporting_details(db, number, record, base, principal, project=None):
    """Resolve the entry's own supporting links without scanning the graph."""
    excluded = ledger.link_exclusions(db, number)
    authored = dict.fromkeys(key for key, _ in content_keys(record["brief"], base)) if excluded is not None else {}
    sources = [(source, source_key(source["url"], base) if source["url"] else None)
               for source in record["sources"]]
    targets = resolve_source_keys(db, set(authored) | {key for _, key in sources if key is not None}, principal)
    related = {}
    visible = {}

    def visible_target(target):
        if target not in visible:
            row = ledger.find_task(db, target) if target is not None else None
            visible[target] = row if (
                row is not None and (project is None or row["project_prefix"] == project)
                and ring1.visible(db, row["project_prefix"], principal)
            ) else None
        return visible[target]

    def add(target):
        if target == number or target in related:
            return
        if row := visible_target(target):
            related[target] = node(row, base, maintained=knowledge.is_maintained(db, row))

    for item in record["related_tasks"]:
        add(item["id"])
    for item in record["relationships"]:
        if isinstance(target := item["target"]["id"], int):
            add(target)
    for key in authored:
        target = targets.get(key)
        if ("related", str(target)) not in excluded:
            add(target)

    evidence = {}
    for source, key in sources:
        if key is None:
            evidence.setdefault(source["url"] or source["label"], source)
        elif isinstance(key, int):
            if visible_target(targets.get(key)) is not None:
                href = f"{base}/activity/events/{key}"
                if key not in evidence or source["url"] == href:
                    evidence[key] = {**source, "url": href}
        else:
            add(targets.get(key))
    return {"related": list(related.values()), "sources": list(evidence.values())}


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
            f"{base}/tickets/{key}", f"{base}/knowledge/{key}", f"{base}/knowledge?entry={key}",
            f"{base}/tickets/{anchor}", f"{base}/knowledge/{anchor}",
            f"{base}/#knowledge?entry={key}", f"{base}#knowledge?entry={key}",
            f"{base}/#task-{anchor}", f"{base}#task-{anchor}",
            f"{base}/#task-{key}", f"{base}#task-{key}",
        )
    ))


def visible_scope(db, column, principal, project):
    scope, bindings = ring1.visibility(db, column, principal)
    return (scope, bindings) if project is None else (f"{scope} AND {column} = ?", (*bindings, project))


def knowledge_rows(db, principal, project):
    scope, bindings = visible_scope(db, "tasks.project_prefix", principal, project)
    return db.execute(
        f"{ledger.current_tasks_sql(db, include_knowledge=True)} WHERE {maintained_record_scope(db)} AND {scope}",
        (knowledge.DECISION_TAG, *bindings),
    )


def content_keys(value, base):
    for token in CONTENT_TOKEN.finditer(value or ""):
        if token["project"]:
            yield f'{token["project"].upper()}-{int(token["number"])}', "related"
        elif token["url"]:
            if (key := source_key(references.trim_url(token["url"]), base)) is not None:
                yield key, "content"
        elif (key := source_key(base + (token["anchor"] or token["fragment"]), base)) is not None:
            yield key, "content"


def content_edges(db, entries, base, principal, *, public_reader=False):
    """Read current authored fields. Resolve aliases once per request."""
    requested = defaultdict(set)
    rows = list(entries)
    projection = None if public_reader else decision_edits.AnswerProjection(db)
    for offset in range(0, len(rows), QUERY_BATCH):
        batch = rows[offset:offset + QUERY_BATCH]
        if projection is not None:
            batch = projection.tasks(batch, disclose=False)
        deleted = activity_deletions.deleted_ids(db, (row["event_id"] for row in batch if row["note"]))
        for row in batch:
            note = row["note"] if not public_reader and row["event_id"] not in deleted else None
            for key, kind in content_keys("\n".join(filter(None, (row["brief"], note))), base):
                requested[key].add((row["id"], kind))
    resolved = resolve_source_keys(db, requested, principal)
    edges = {
        (source, target, kind)
        for key, target in resolved.items()
        for source, kind in requested[key] if source != target
    }
    sources = sorted({source for source, _, _ in edges})
    for offset in range(0, len(sources), QUERY_BATCH):
        exclusions = watches.exclusion_rows(db, sources[offset:offset + QUERY_BATCH])
        if exclusions is None:
            return set()
        for source, kind, target in exclusions:
            if kind == "related":
                edges.discard((source, int(target), "related"))
    return {edge for edge in edges if edge[2] != "related" or (*edge[:2], "content") not in edges}


def saved_edges(db, records):
    """Find incident links. Both endpoints still pass through the visible node selection."""
    if not records:
        return set()
    marks = ", ".join("?" for _ in records)
    keys = tuple(f"task:{number}" for number in records)
    edges = {
        (int(source[5:]), int(target[5:]), kind)
        for source, target, kind in db.execute(f"""
            SELECT source, target, kind FROM task_relationships
            WHERE source IN ({marks}) OR target IN ({marks})
        """, (*keys, *keys))
        if source.startswith("task:") and target.startswith("task:")
    }
    edges.update((work, goal, CONTRIBUTION) for work, goal in contributions(db, records) if isinstance(goal, int))
    edges.update((child, parent, "peer_request") for child, parent in db.execute(f"""
        SELECT task_id, source_task_id FROM peer_asks
        WHERE task_id IN ({marks}) OR source_task_id IN ({marks})
    """, (*records, *records)))
    return edges


def relationships(db, center, base, principal, *, project=None, after=0, active_only=False, public_reader=False):
    number = center["id"]
    scope, bindings = visible_scope(db, "neighbor.project_prefix", principal, project)
    if active_only:
        scope += f" AND {knowledge.active_sql(db, 'neighbor.id')}"
    choices = {}
    edges = set()

    def query_neighbors(query, parameters):
        return db.execute(f"""
            SELECT neighbor.id, neighbor.project_prefix, neighbor.project_number, neighbor.title, neighbor.record_kind
            FROM tasks AS neighbor
            JOIN ({query}) AS linked ON linked.task_id = neighbor.id
            WHERE neighbor.id <> ? AND neighbor.id > ? AND {scope}
            GROUP BY neighbor.id ORDER BY neighbor.id LIMIT ?
        """, (*parameters, number, after, *bindings, NEIGHBOR_LIMIT + 1))

    def add(query, parameters, kind, *, outgoing):
        for row in query_neighbors(query, parameters):
            choices[row["id"]] = row
            source, target = (number, row["id"]) if outgoing else (row["id"], number)
            edges.add((source, target, kind))

    if watches.has_table(db, "task_references"):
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
                ? || '/#event-' || events.id || '-log', ? || '#event-' || events.id || '-log',
                ? || '/activity/events/' || events.id
            )
            WHERE events.task_id = ?
        """, (base, base, base, number), "source", outgoing=False)
    stages = knowledge.stage_rows(db)
    add(f"SELECT entry_id AS task_id FROM ({stages}) AS stage WHERE source_id = ?", (number,), "stage", outgoing=True)
    add(f"SELECT source_id AS task_id FROM ({stages}) AS stage WHERE entry_id = ?", (number,), "stage", outgoing=False)

    entries = {row["id"]: row for row in knowledge_rows(db, principal, project)}
    authored = content_edges(db, entries.values(), base, principal, public_reader=public_reader)
    authored.update(saved_edges(db, [number]))
    direct = sorted({
        neighbor
        for source, target, _ in authored
        if number in (source, target) and (neighbor := target if source == number else source) > after
    })
    visible_direct = 0
    for offset in range(0, len(direct), QUERY_BATCH):
        batch = direct[offset:offset + QUERY_BATCH]
        marks = ", ".join("?" for _ in batch)
        rows = {row["id"]: row for row in query_neighbors(
            f"SELECT id AS task_id FROM tasks WHERE id IN ({marks})", batch,
        )}
        choices.update(rows)
        visible_direct += len(rows)
        if visible_direct > NEIGHBOR_LIMIT:
            break

    neighbors = dict(sorted(choices.items())[:NEIGHBOR_LIMIT])
    edges.update(selected_edges(db, neighbors, base, principal, stages))
    edges.update(authored)
    center_node = node(center, base, maintained=True)
    visible = {number: center_node, **{key: node(row, base, maintained=key in entries) for key, row in neighbors.items()}}
    truncated = len(choices) > NEIGHBOR_LIMIT
    return {
        "center": center_node,
        "nodes": [visible[key] for key in neighbors],
        "edges": render_edges(visible, edges),
        "truncated": truncated,
        **({"next_after": str(next(reversed(neighbors)))} if truncated else {}),
    }


def render_edges(visible, edges):
    return [{"from": visible[source]["id"], "to": visible[target]["id"], "type": kind}
            for source, target, kind in sorted(edges) if source in visible and target in visible]


def incoming_sources(db, targets, base, principal, *, sources=None):
    """Find saved direct and Activity links with the indexed reference URL."""
    if not watches.has_table(db, "task_references"):
        return
    marks = ", ".join("?" for _ in targets)
    urls = [(url, target) for target, row in targets.items() for url in source_urls(db, row, base, principal)]
    for offset in range(0, len(urls), QUERY_BATCH):
        batch = urls[offset:offset + QUERY_BATCH]
        values = ", ".join("(?, ?)" for _ in batch)
        bindings = tuple(value for pair in batch for value in pair)
        for source, target in db.execute(f"""
            WITH selected_urls(url, target) AS (VALUES {values})
            SELECT reference.task_id, selected_urls.target FROM selected_urls
            JOIN task_references AS reference ON reference.url = selected_urls.url
            WHERE reference.task_id <> selected_urls.target
        """, bindings):
            if sources is None or source in sources:
                yield source, target
    # Keep the URL index lookup independent of source membership. Combining the
    # source ID list with the URL join makes SQLite probe once per event/source pair.
    for source, target in db.execute(f"""
        SELECT reference.task_id, events.task_id FROM events
        JOIN task_references AS reference ON reference.url IN (
            ? || '/#event-' || events.id || '-log', ? || '#event-' || events.id || '-log',
            ? || '/activity/events/' || events.id
        )
        WHERE events.task_id IN ({marks}) AND reference.task_id <> events.task_id
    """, (base, base, base, *targets)):
        if sources is None or source in sources:
            yield source, target


def record_batches(records):
    numbers = list(records)
    for offset in range(0, len(numbers), QUERY_BATCH):
        yield {number: records[number] for number in numbers[offset:offset + QUERY_BATCH]}


def selected_edges(db, records, base, principal, stages):
    edges = set()
    if len(records) < 2:
        return edges
    for batch in record_batches(records):
        marks = ", ".join("?" for _ in batch)
        edges.update((source, target, "source") for source, target in incoming_sources(
            db, batch, base, principal, sources=records,
        ))
        edges.update((source, target, "stage") for source, target in db.execute(f"""
            SELECT source_id, entry_id FROM ({stages}) AS stage
            WHERE source_id IN ({marks}) AND source_id <> entry_id
        """, tuple(batch)) if target in records)
        edges.update(saved_edges(db, batch))
    return edges


def resolve_source_keys(db, keys, principal):
    """Resolve distinct keys in batches while checking alias-project visibility."""
    event_ids = [key for key in keys if isinstance(key, int)]
    requested = defaultdict(set)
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
                requested[project, number].add(key)
    targets = {}
    for offset in range(0, len(event_ids), QUERY_BATCH):
        batch = event_ids[offset:offset + QUERY_BATCH]
        marks = ", ".join("?" for _ in batch)
        targets.update(db.execute(f"SELECT id, task_id FROM events WHERE id IN ({marks})", batch))
    keys_by_project = sorted(requested)
    for offset in range(0, len(keys_by_project), QUERY_BATCH):
        batch = keys_by_project[offset:offset + QUERY_BATCH]
        values = ", ".join("(?, ?)" for _ in batch)
        bindings = tuple(value for pair in batch for value in pair)
        for project, number, task_id in db.execute(f"""
            WITH requested(project, number) AS (VALUES {values})
            SELECT requested.project, requested.number, COALESCE(default_ticket.id, project_ticket.id, alias.task_id)
            FROM requested
            LEFT JOIN tasks AS default_ticket ON requested.project = ?
                AND default_ticket.project_prefix = requested.project AND default_ticket.id = requested.number
            LEFT JOIN tasks AS project_ticket ON requested.project <> ?
                AND project_ticket.project_prefix = requested.project AND project_ticket.project_number = requested.number
            LEFT JOIN task_project_aliases AS alias ON alias.project_prefix = requested.project
                AND alias.project_number = requested.number
            WHERE default_ticket.id IS NOT NULL OR project_ticket.id IS NOT NULL OR alias.task_id IS NOT NULL
        """, (*bindings, projects.DEFAULT, projects.DEFAULT)):
            targets.update((key, task_id) for key in requested[project, number])
    return targets


def linked_tickets(db, entries, base, principal, project, stages, authored, limit):
    candidates = {target for _, target, _ in authored}
    for batch in record_batches(entries):
        marks = ", ".join("?" for _ in batch)
        candidates.update(source for source, _ in incoming_sources(db, batch, base, principal))
        urls = db.execute(f"SELECT DISTINCT url FROM task_references WHERE task_id IN ({marks})", tuple(batch))
        candidates.update(resolve_source_keys(db, {source_key(url, base) for url, in urls} - {None}, principal).values())
        for source, target, _ in saved_edges(db, batch):
            candidates.update((source, target))
        for source, target in db.execute(f"""
            SELECT source_id, entry_id FROM ({stages}) AS stage
            WHERE source_id IN ({marks}) OR entry_id IN ({marks})
        """, (*batch, *batch)):
            candidates.update((source, target))

    scope, bindings = visible_scope(db, "tasks.project_prefix", principal, project)
    numbers = sorted(candidates - entries.keys())
    tickets = {}
    if not numbers:
        return tickets
    current = ledger.current_tasks_sql(db, include_knowledge=True)
    maintained = maintained_record_scope(db)
    for offset in range(0, len(numbers), QUERY_BATCH):
        batch = numbers[offset:offset + QUERY_BATCH]
        marks = ", ".join("?" for _ in batch)
        for row in db.execute(f"""
            {current}
            WHERE tasks.id IN ({marks}) AND NOT {maintained} AND {scope}
            ORDER BY tasks.id LIMIT ?
        """, (*batch, knowledge.DECISION_TAG, *bindings, limit + 1 - len(tickets))):
            tickets[row["id"]] = row
        if len(tickets) > limit:
            break
    return tickets


def global_relationships(db, maintained, base, principal, *, project=None, public_reader=False):
    entries = {row["id"]: row for row in maintained[:GLOBAL_KNOWLEDGE_LIMIT]}
    if not entries:
        return {"nodes": [], "edges": [], "truncated": False}
    stages = knowledge.stage_rows(db)
    authored = content_edges(db, entries.values(), base, principal, public_reader=public_reader)
    tickets = linked_tickets(db, entries, base, principal, project, stages, authored, GLOBAL_TICKET_LIMIT)
    records = {**entries, **dict(list(tickets.items())[:GLOBAL_TICKET_LIMIT])}
    visible = {number: node(row, base, maintained=number in entries) for number, row in records.items()}
    more_entries = len(maintained) > GLOBAL_KNOWLEDGE_LIMIT
    return {
        "nodes": list(visible.values()),
        "edges": render_edges(visible, selected_edges(db, records, base, principal, stages) | authored),
        "truncated": more_entries or len(tickets) > GLOBAL_TICKET_LIMIT,
        **({"next_before": str(maintained[GLOBAL_KNOWLEDGE_LIMIT - 1]["event_id"])} if more_entries else {}),
    }


def progressive_graph(db, maintained, base, principal, *, project, public_reader, offset):
    """Send Knowledge first, then tickets by ID. Emit each edge with its later endpoint."""
    end = offset + GLOBAL_KNOWLEDGE_LIMIT
    records = {row["id"]: row for row in maintained[:end]}
    stages = knowledge.stage_rows(db)
    authored = content_edges(db, records.values(), base, principal, public_reader=public_reader)
    more = len(maintained) > end
    entry_count = len(records)
    if records and not more:
        room = end - entry_count
        tickets = linked_tickets(db, records, base, principal, project, stages, authored, room)
        more = len(tickets) > room
        records.update(list(tickets.items())[:room])
    fresh = set(list(records)[offset:])
    visible = {number: node(row, base, maintained=index < entry_count)
               for index, (number, row) in enumerate(records.items())}
    edges = selected_edges(db, records, base, principal, stages) | authored
    return {
        "nodes": [item for number, item in visible.items() if number in fresh],
        "edges": render_edges(visible, (edge for edge in edges if edge[0] in fresh or edge[1] in fresh)),
        "truncated": more,
        **({"next_cursor": str(end)} if more else {}),
    }
