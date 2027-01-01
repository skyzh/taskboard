"""Accept an exact merge observation from one repository-scoped watcher."""

from datetime import datetime
import json
import re

import tasks_core as ledger
import tasks_extensions as extensions
import tasks_github as github
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage as storage
import tasks_wait_verifier as wait_verifier
import watches


LOOKUP = "github-wait-targets"
SUBMIT = "submit-github-wait-event"
LOOKUP_FIELDS = {"repository": "Enrolled canonical GitHub repository.", "pull": "Positive pull request number."}
SUBMIT_FIELDS = {
    **LOOKUP_FIELDS,
    "ticket": "Canonical waiting ticket returned by the lookup.",
    "wait_event_id": "Exact reviewed Wait Activity ID returned by the lookup.",
    "event": "The event kind pull-merged.",
    "merge_sha": "Full lowercase landed merge SHA.",
    "provider_at": "Canonical GitHub merged_at timestamp in UTC.",
    "event_id": "Stable logical event identity merged:<merge_sha> within this pull request.",
}
ACTIONS = {LOOKUP: ("GET", LOOKUP_FIELDS), SUBMIT: ("POST", SUBMIT_FIELDS)}
ENROLLMENT = frozenset({"context", *ACTIONS})
ENROLLMENT_VALUE = ",".join(sorted(ENROLLMENT))
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS github_wait_watcher_scopes (
        principal TEXT PRIMARY KEY REFERENCES external_agent_enrollments (principal),
        repository TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS github_wait_watcher_receipts (
        principal TEXT NOT NULL REFERENCES github_wait_watcher_scopes (principal),
        repository TEXT NOT NULL,
        pull BIGINT NOT NULL,
        task_id BIGINT NOT NULL REFERENCES tasks (id),
        wait_event_id BIGINT NOT NULL REFERENCES events (id),
        event_id TEXT NOT NULL,
        request TEXT NOT NULL,
        result TEXT NOT NULL,
        PRIMARY KEY (principal, repository, pull, task_id, wait_event_id, event_id)
    )""",
)


class Rejected(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def canonical_repository(value):
    if not isinstance(value, str) or not extensions.REPOSITORY.fullmatch(value) or value != value.lower():
        raise Rejected("Use the canonical lowercase GitHub owner/repository.")
    return value


def scope_repository(db, project, principal, configuration):
    condition = configuration.get(project, {}).get(extensions.EVENTS)
    if (condition is None or condition.merge is None or ring1.private(db, project)
            or projects.archived_at(db, project) is not None):
        return None
    if principal is None:
        return condition.repository
    scope = db.execute("SELECT repository FROM github_wait_watcher_scopes WHERE principal = ?", (principal,)).fetchone()
    if scope is None or scope["repository"] != condition.repository:
        return None
    return scope["repository"]


def pull_number(value):
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,18}", value):
        value = int(value)
    if type(value) is not int or not 0 < value <= projects.MAX_ID:
        raise Rejected("Use a positive GitHub pull request number.")
    return value


def exact_wait(task, item):
    if task["state"] != "waiting" or not task["dri"]:
        return None
    context = ledger.event_context(task)
    target = (context.get("external_wait") or {}).get("github") or {}
    if (context.get("reviewed_wait") and target.get("event") == "merged" and target.get("pull") == item.url
            and target.get("project") == projects.row_project(task)):
        return target.get("source_id")
    return None


def lookup(db, project, item):
    rows = db.execute("""
        SELECT tasks.id, sources.id AS source_id FROM sources
        JOIN task_sources ON task_sources.source_id = sources.id
        JOIN tasks ON tasks.id = task_sources.task_id
        WHERE sources.kind = 'github' AND LOWER(RTRIM(sources.target, '/')) = ? AND tasks.project_prefix = ?
        ORDER BY tasks.project_number, tasks.id
    """, (item.url, project)).fetchall()
    items = []
    for row in rows:
        task = ledger.get_task(db, row["id"])
        if exact_wait(task, item) == row["source_id"]:
            items.append({"ticket": projects.row_reference(task), "wait_event_id": task["event_id"]})
    return {"items": items}


def parse_submission(data):
    commit, time = data["merge_sha"], data["provider_at"]
    if (type(data["pull"]) is not int or data["event"] != "pull-merged"
            or not isinstance(commit, str) or not extensions.COMMIT.fullmatch(commit)
            or data["event_id"] != f"merged:{commit}"):
        raise Rejected("Use the exact pull-merged event and its full landed SHA.")
    if not isinstance(time, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", time):
        raise Rejected("Use the canonical UTC merge time.")
    try:
        datetime.fromisoformat(time)
    except ValueError as error:
        raise Rejected("Use a valid UTC merge time.") from error
    wait_event = data["wait_event_id"]
    if type(wait_event) is not int or not 0 < wait_event <= projects.MAX_ID:
        raise Rejected("Use the exact reviewed Wait Activity ID.")
    if not isinstance(data["ticket"], str) or "-" not in data["ticket"]:
        raise Rejected("Use the canonical waiting ticket returned by the lookup.")
    return commit, time, wait_event


def merge_observation(db, number, source, item, commit, at):
    if not extensions.already_recorded(db, number, source, f"merged:{commit}"):
        return None
    return db.execute(f"""
        SELECT id FROM events WHERE task_id = ? AND action = 'log'
          AND (actor = ? OR actor LIKE 'watcher:%' OR actor LIKE 'external-agent:%')
          AND {storage.json_value('context', 'extension')} = 'github-events'
          AND {storage.json_value('context', 'github_event')} = 'pull-merged'
          AND {storage.json_value('context', 'github_source')} = ?
          AND {storage.json_value('context', 'merge_commit')} = ? AND {storage.json_value('context', 'provider_at')} = ?
        ORDER BY id LIMIT 1
    """, (number, extensions.ACTOR, item.url, commit, at)).fetchone()


def linked_source(db, number, item):
    return next((source["id"] for source in watches.linked_sources(db, number)
                 if source["kind"] == "github" and source["target"].lower().rstrip("/") == item.url), None)


def released(db, project, number, wait_event, item, commit, at):
    rows = db.execute("""
        SELECT id, context FROM events WHERE task_id = ? AND id > ? AND action = 'resume'
          AND state = 'ready' AND (actor = 'Taskboard' OR actor LIKE 'watcher:%' OR actor LIKE 'external-agent:%') ORDER BY id
    """, (number, wait_event)).fetchall()
    for row in rows:
        context = ledger.event_context(row)
        evidence = context.get("verified_github_wait") or {}
        target = evidence.get("github") or {}
        if (context.get("confirmed_blocker_event") != wait_event or evidence.get("provider_at") != at
                or evidence.get("event") != "pull-merged" or target.get("pull") != item.url or target.get("project") != project
                or target.get("event") != "merged"):
            continue
        source = merge_observation(db, number, target.get("source_id"), item, commit, at)
        if source is not None and source["id"] == evidence.get("source_event_id"):
            initial = db.execute("SELECT context FROM events WHERE id = ? AND task_id = ? AND state = 'waiting'",
                                 (wait_event, number)).fetchone()
            if initial is not None and ledger.event_context(initial).get("reviewed_wait"):
                return {"ready_event_id": row["id"], "source_event_id": source["id"]}
    return None


def previous_receipt(db, identity, payload):
    previous = db.execute("""
        SELECT request, result FROM github_wait_watcher_receipts
        WHERE principal = ? AND repository = ? AND pull = ? AND task_id = ? AND wait_event_id = ? AND event_id = ?
    """, identity).fetchone()
    if previous is None:
        return None
    if previous["request"] != payload:
        raise Rejected("This watcher event identity already has different evidence.", 409)
    return json.loads(previous["result"])


def submit(db, project, principal, item, data, *, reader, require_grant):
    commit, claimed_at, wait_event = parse_submission(data)
    try:
        if projects.identifier(data["ticket"])[0] != project:
            raise Rejected("The ticket is outside the watcher project.", 403)
        number = projects.resolve(db, data["ticket"])
    except LookupError as error:
        raise Rejected("The waiting ticket is unavailable.", 404) from error
    task = ledger.find_task(db, number)
    if task is None or projects.row_project(task) != project or projects.row_reference(task) != data["ticket"]:
        raise Rejected("The waiting ticket is unavailable.", 404)
    identity = (principal, github.repository(item), item.number, number, wait_event, data["event_id"])
    payload = json.dumps(data, sort_keys=True)
    if previous := previous_receipt(db, identity, payload):
        return previous
    expected = exact_wait(task, item) if task["event_id"] == wait_event else None
    linked = linked_source(db, number, item)
    proof = released(db, project, number, wait_event, item, commit, claimed_at) if expected is None else None
    if (expected is None and proof is None) or (expected is not None and expected != linked):
        raise Rejected("The exact reviewed GitHub wait is no longer current.", 409)
    try:
        provider_at = github.verified_merge(db, expected, item, commit, reader) if proof is None else claimed_at
    except (github.RefreshDeferred, LookupError) as error:
        raise Rejected("GitHub verification is temporarily unavailable. Retry this exact event.", 503) from error
    except ValueError as error:
        raise Rejected(str(error), 409) from error
    if provider_at != claimed_at:
        raise Rejected("GitHub reported a different merge time.", 409)

    with storage.write(db):
        require_grant(db)
        task = ledger.find_task(db, number)
        if task is None or projects.row_project(task) != project or projects.row_reference(task) != data["ticket"]:
            raise Rejected("The waiting ticket is unavailable.", 404)
        if previous := previous_receipt(db, identity, payload):
            return previous
        result = {"event_id": data["event_id"], "wait_event_id": wait_event, "provider_at": provider_at}
        if existing := released(db, project, number, wait_event, item, commit, provider_at):
            result.update(disposition="already-applied", **existing)
        elif task["event_id"] != wait_event or exact_wait(task, item) != expected:
            result["disposition"] = "superseded"
        elif provider_at <= task["at"]:
            result["disposition"] = "not-applicable"
        else:
            linked = linked_source(db, number, item)
            if expected is None or linked != expected:
                raise Rejected("The exact linked GitHub source changed.", 409)
            if existing := merge_observation(db, number, expected, item, commit, provider_at):
                wait_verifier.release_github_wait(db, task, expected, existing["id"],
                                                  github.pull_merge_evidence(item, commit, provider_at), actor=principal)
            else:
                github.record_pull_merge(db, number, expected, item, commit, provider_at, extensions.Actions(),
                                         defer_merge_notification=True, watcher=principal)
            if (ready := released(db, project, number, wait_event, item, commit, provider_at)) is None:
                raise Rejected("The verified GitHub observation could not release the exact wait.", 409)
            result.update(disposition="applied", **ready)
            ledger.bump_revision(db, project)
        db.execute("INSERT INTO github_wait_watcher_receipts VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   (*identity, payload, json.dumps(result)))
        return result
