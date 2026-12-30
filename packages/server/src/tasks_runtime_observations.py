"""Prospective runtime evidence for explicitly enrolled agents in a project."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import json
import re
from uuid import UUID

import tasks_notification_log as notices
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage


RETENTION = timedelta(days=7)
MINUTE = timedelta(minutes=1)
REPORTER_HEALTH_WINDOW = timedelta(hours=1)
MAX_SAMPLE_AGE = timedelta(minutes=2)
STATES = frozenset(("working", "idle", "unavailable", "unknown"))
RAFT_ACTIVITIES = frozenset(("online", "thinking", "working", "error", "offline"))

DIRECTORY_ACTIVITIES = frozenset(("busy", "idle", "unknown", "inactive"))
DIRECTORY_COLUMN = "directory_activity TEXT CHECK (directory_activity IN ('busy', 'idle', 'unknown', 'inactive'))"

SCHEMA = f"""CREATE TABLE IF NOT EXISTS runtime_observations (
    project TEXT NOT NULL REFERENCES projects (prefix),
    owner TEXT NOT NULL REFERENCES board_principals (ledger_key),
    slot TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    run_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('working', 'idle', 'unavailable', 'unknown')),
    raft_activity TEXT,
    raft_status TEXT,
    {DIRECTORY_COLUMN},
    PRIMARY KEY (project, owner, slot)
)"""


def ensure_schema(db):
    db.execute(SCHEMA)
    columns = tasks_storage.table_columns(db, "runtime_observations")
    if "raft_activity" not in columns:
        db.execute("ALTER TABLE runtime_observations ADD COLUMN raft_activity TEXT")
    if "raft_status" not in columns:
        db.execute("ALTER TABLE runtime_observations ADD COLUMN raft_status TEXT")
    if "directory_activity" not in columns:
        db.execute(f"ALTER TABLE runtime_observations ADD COLUMN {DIRECTORY_COLUMN}")


def configuration(environ):
    project = environ.get("TASKS_RUNTIME_PILOT_PROJECT")
    subject = environ.get("TASKS_RUNTIME_PILOT_AGENT_SUBJECT")
    configured = defaultdict(set)
    if project or subject:
        if not project or not subject:
            raise ValueError("Configure both a runtime pilot project and a consenting agent subject.")
        configured[projects.prefix(project)].add(str(UUID(subject)))

    if raw := environ.get("TASKS_RUNTIME_ENROLLMENTS"):
        try:
            rows = json.loads(raw)
            if not isinstance(rows, list):
                raise ValueError
            for row in rows:
                if (not isinstance(row, dict) or row.keys() != {"project", "agent_subject"}
                        or not all(isinstance(value, str) for value in row.values())):
                    raise ValueError
                configured[projects.prefix(row["project"])].add(str(UUID(row["agent_subject"])))
        except ValueError:
            raise ValueError(
                "Set TASKS_RUNTIME_ENROLLMENTS to a JSON array of project and agent_subject UUID pairs."
            ) from None
    return {project: frozenset(subjects) for project, subjects in configured.items()}


def utc(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != timedelta(0):
        raise ValueError("Supply a UTC timestamp.")
    return parsed.astimezone(timezone.utc)


def timestamp(value):
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def observation(state, at, run_id, now, raft_status=None):
    sample = utc(at)
    if (state not in (RAFT_ACTIVITIES if raft_status is not None else STATES) or sample.microsecond
            or not now - MAX_SAMPLE_AGE <= sample <= now):
        raise ValueError("Supply a valid state and a recent UTC timestamp with whole seconds.")
    if raft_status is not None:
        expected = rf"(?:active|inactive|stopped); {re.escape(state)}"
        if state == "online":
            expected += "(?:: Idle)?"
        elif state == "offline":
            expected += "|stopped"
        if not re.fullmatch(expected, raft_status):
            raise ValueError("Supply the original Raft status label for the recorded activity.")
    return timestamp(sample), str(UUID(run_id))


def prune_expired(db, now):
    if tasks_storage.has_table(db, "runtime_observations"):
        db.execute("DELETE FROM runtime_observations WHERE observed_at < ?", (timestamp(now - RETENTION),))


def record(db, project, owner, at, run_id, state, raft_status=None):
    slot = timestamp(utc(at).replace(second=0))
    source = state if raft_status is not None else None
    legacy_state = "unknown" if source is not None else state
    values = (at, run_id, legacy_state, source, raft_status)
    db.execute("""INSERT INTO runtime_observations (project, owner, slot, observed_at, run_id, state, raft_activity, raft_status)
                  VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (project, owner, slot) DO NOTHING""",
               (project, owner, slot, *values))
    saved = db.execute("""SELECT observed_at, run_id, state, raft_activity, raft_status, directory_activity
                          FROM runtime_observations
                          WHERE project = ? AND owner = ? AND slot = ?""",
                       (project, owner, slot)).fetchone()
    return saved["directory_activity"] is None and tuple(
        saved[key] for key in ("observed_at", "run_id", "state", "raft_activity", "raft_status")
    ) == values


def record_directory(db, project, owner, at, run_id, activity):
    """Store a coarse reading for a minute only if it has no other reading."""
    if activity not in DIRECTORY_ACTIVITIES:
        raise ValueError("Supply a valid directory activity.")
    slot = timestamp(utc(at).replace(second=0))
    inserted = db.execute("""
        INSERT INTO runtime_observations (project, owner, slot, observed_at, run_id, state, directory_activity)
        VALUES (?, ?, ?, ?, ?, 'unknown', ?) ON CONFLICT (project, owner, slot) DO NOTHING
        """, (project, owner, slot, at, run_id, activity))
    return inserted.rowcount == 1


def intervals(samples, start, end, retained_since, *, bounds=None, format_time=timestamp):
    result = []

    def append(left, right, state, reading=None, activity=None, status=None, directory_activity=None):
        if (result and result[-1]["state"] == state
                and bool(result[-1]["readings"]) == (reading is not None)
                and result[-1].get("raft_activity") == activity and result[-1].get("raft_status") == status
                and result[-1].get("directory_activity") == directory_activity):
            result[-1]["end_at"] = right
        else:
            result.append({"start_at": format_time(left), "end_at": right, "state": state, "readings": []})
            if activity is not None:
                result[-1].update(raft_activity=activity, raft_status=status)
            if directory_activity is not None:
                result[-1]["directory_activity"] = directory_activity
        if reading is not None:
            result[-1]["readings"].append(reading)

    cursor = start
    for sample in samples:
        if bounds is None:
            slot = utc(sample["slot"])
            low, high = max(start, slot, retained_since), min(end, slot + MINUTE)
        else:
            low, high = bounds(sample["slot"])
        if high <= low:
            continue
        if cursor < low:
            append(cursor, low, "unknown")
        append(low, high, sample["state"], sample["observed_at"], sample["raft_activity"], sample["raft_status"],
               sample["directory_activity"])
        cursor = high
    if cursor < end:
        append(cursor, end, "unknown")
    for interval in result:
        interval["end_at"] = format_time(interval["end_at"])
    return result


def project_agents(db, project, roster, *, principal):
    agents = notices.project_agents(db, project, roster, principal=principal)
    if ring1.private(db, project):
        members = ring1.members(db, project)
        return [agent for agent in agents if agent["ledger_key"] in members]
    return agents


def project_samples(db, project, owners, start, end, now, *, ordered=True):
    if not owners:
        return []
    placeholders = ", ".join("?" for _ in owners)
    order = "ORDER BY observed_at" if ordered else ""
    return db.execute(f"""SELECT owner, slot, observed_at, state, raft_activity, raft_status, directory_activity
                          FROM runtime_observations
                          WHERE project = ? AND owner IN ({placeholders}) AND slot >= ? AND slot < ?
                          AND observed_at >= ? AND observed_at <= ? {order}""",
                      (project, *owners, timestamp(start.replace(second=0)), timestamp(end),
                       timestamp(now - RETENTION), timestamp(min(now, end)))).fetchall()


def _visible_enrollments(db, enrollments, roster, principal, project=None, *, visible_agents=None):
    visibility, bindings = ring1.visibility(db, "projects.prefix", principal)
    visible = db.execute(f"SELECT prefix FROM projects WHERE {visibility} ORDER BY prefix", bindings)
    for (prefix,) in visible:
        if (project is not None and prefix != project) or not (subjects := enrollments.get(prefix)):
            continue
        project_roster = roster if prefix == projects.DEFAULT else {}
        agents = visible_agents if project == prefix else None
        if agents is None:
            agents = project_agents(db, prefix, project_roster, principal=principal)
        enrolled = [agent for agent in agents if agent["subject"] in subjects]
        yield prefix, enrolled


def reporter_health(db, enrollments, roster, *, project, principal, now, visible_agents=None, visible=None):
    """Read scoped reporter evidence independently of the chart's selected period."""
    rows = []
    end = now.replace(second=0, microsecond=0)
    start = end - REPORTER_HEALTH_WINDOW
    if visible is None:
        visible = _visible_enrollments(db, enrollments, roster, principal, project, visible_agents=visible_agents)
    for prefix, enrolled in visible:
        rows.extend(project_reporter_health(db, prefix, enrolled, start, end, now))
    return {"window_seconds": int(REPORTER_HEALTH_WINDOW.total_seconds()), "reporters": rows}


def project_reporter_health(db, project, enrolled, start, end, now):
    if not enrolled:
        return
    owners = [agent["ledger_key"] for agent in enrolled]
    owner_values = ", ".join("(?)" for _ in owners)
    retained_since, observed_through = timestamp(now - RETENTION), timestamp(now)
    # Find the edges by slot and count only the health window. Each read
    # still applies the observed-at bounds, independently of the slot.
    # Bind the project in the latest-slot lookup so PostgreSQL can probe once per owner.
    observations = db.execute(f"""
        WITH enrolled (owner) AS (VALUES {owner_values})
        SELECT enrolled.owner,
               (SELECT sample.slot FROM runtime_observations AS sample
                 WHERE sample.project = latest.project AND sample.owner = enrolled.owner
                   AND sample.observed_at >= ? AND sample.observed_at <= ?
                 ORDER BY sample.slot LIMIT 1) AS first_slot,
               (SELECT COUNT(*) FROM runtime_observations AS sample
                 WHERE sample.project = latest.project AND sample.owner = enrolled.owner
                   AND sample.slot >= ? AND sample.slot < ?
                   AND sample.observed_at >= ? AND sample.observed_at <= ?) AS accepted,
               latest.observed_at, latest.directory_activity
          FROM enrolled
          JOIN runtime_observations AS latest
            ON latest.project = ? AND latest.owner = enrolled.owner
           AND latest.slot = (SELECT sample.slot FROM runtime_observations AS sample
                 WHERE sample.project = ? AND sample.owner = enrolled.owner
                   AND sample.observed_at >= ? AND sample.observed_at <= ?
                 ORDER BY sample.slot DESC LIMIT 1)
    """, (*owners, retained_since, observed_through, timestamp(start), timestamp(end),
          retained_since, observed_through, project, project, retained_since, observed_through))
    receipts = {row["owner"]: row for row in observations}
    for agent in enrolled:
        owner = agent["ledger_key"]
        receipt = receipts.get(owner)
        row = {
            "id": owner, "name": agent["name"], "project": project, "source": None,
            "latest_source": None, "cadence_seconds": None, "last_accepted_at": None,
            "freshness": "no_samples", "missed_samples": None, "expected_samples": None,
            "state": None, "last_failure": None,
        }
        if receipt is not None:
            expected = max(0, (end - max(start, utc(receipt["first_slot"]))) // MINUTE)
            latest = receipt["observed_at"]
            row.update(
                latest_source="shared" if receipt["directory_activity"] is not None else "standalone",
                cadence_seconds=int(MINUTE.total_seconds()), last_accepted_at=latest,
                freshness="fresh" if now - utc(latest) <= MINUTE else "late",
                missed_samples=expected - receipt["accepted"], expected_samples=expected,
            )
        yield row


def listing(db, project, roster, *, principal, subjects, start, end, now, visible_agents=None):
    agents = visible_agents
    if agents is None:
        agents = project_agents(db, project, roster, principal=principal)
    owners = [agent["ledger_key"] for agent in agents if agent["subject"] in subjects]
    samples = defaultdict(list)
    cutoff = now - RETENTION
    observed_through = None
    for row in project_samples(db, project, owners, start, end, now):
        samples[row["owner"]].append(row)
        observed_through = row["observed_at"]

    # Only share geometry inside this listing, where clipping limits are identical.
    # Skip sparse charts and cap both caches at a day plus the clipped edges.
    bounds, format_time = None, timestamp
    if end - start <= timedelta(days=1) and sum(map(len, samples.values())) * MINUTE > 2 * (end - start):
        @lru_cache(maxsize=1442)
        def bounds(value):
            slot = utc(value)
            return max(start, slot, cutoff), min(end, slot + MINUTE)

        format_time = lru_cache(maxsize=1442)(timestamp)

    return {
        "project": project, "from": timestamp(start), "to": timestamp(end),
        "observed_through": observed_through,
        "agents": [
            {"id": agent["ledger_key"], "name": agent["name"],
             "intervals": intervals(samples[agent["ledger_key"]], start, end, cutoff,
                                    bounds=bounds, format_time=format_time)}
            for agent in agents
        ],
    }


def merge_project_samples(slots):
    """Keep one observed minute, with uncertainty when its sources disagree."""
    for slot in sorted(slots):
        readings = slots[slot]
        latest = max(readings, key=lambda reading: reading["observed_at"])
        readings_states = {
            (row["state"], row["raft_activity"], row["raft_status"], row["directory_activity"]) for row in readings
        }
        if len(readings_states) == 1:
            yield latest
        else:
            yield {**dict(latest), "state": "unknown", "raft_activity": None, "raft_status": None,
                   "directory_activity": None}


def all_projects(db, enrollments, roster, *, principal, start, end, now, visible=None):
    names = {}
    samples = defaultdict(lambda: defaultdict(list))
    coverage = []
    if visible is None:
        visible = _visible_enrollments(db, enrollments, roster, principal)
    for project, agents in visible:
        enrolled = {agent["ledger_key"]: agent["name"] for agent in agents}
        names.update(enrolled)
        observed_through = None
        # The merged timeline puts samples in slot order after combining projects.
        for row in project_samples(db, project, enrolled, start, end, now, ordered=False):
            samples[row["owner"]][row["slot"]].append(row)
            at = row["observed_at"]
            if observed_through is None or at > observed_through:
                observed_through = at
        coverage.append({"project": project, "coverage": "readings" if observed_through else "no_readings",
                         "observed_through": observed_through})

    return {
        "scope": "all", "from": timestamp(start), "to": timestamp(end),
        "observed_through": max((row["observed_through"] for row in coverage if row["observed_through"]), default=None),
        "projects": coverage,
        "agents": [
            {"id": owner, "name": name,
             "intervals": intervals(merge_project_samples(samples[owner]), start, end, now - RETENTION)}
            for owner, name in sorted(names.items(), key=lambda item: (item[1].casefold(), item[0]))
        ],
    }
