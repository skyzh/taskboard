"""Collect coarse Stats observations from the board's fixed Raft installation."""

from base64 import b64encode
from collections import Counter
from datetime import datetime, timezone
from http.client import HTTPException
import json
from urllib.parse import urlsplit
from urllib.request import Request
from uuid import uuid4

from raft_auth import _base_url, _BEARER, _canonical_uuid, _RAFT_API_ORIGIN, _send
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_runtime_observations as runtime
import tasks_storage


INSTALLATION_SETTING = "TASKS_RUNTIME_DIRECTORY_INSTALLATION_ID"
_ACTIVE = ("busy", "idle", "unknown")


class DirectoryError(ValueError):
    """A fixed diagnostic that excludes provider documents and credentials."""


def _request(origin, path, authorization, transport, body=None):
    headers = {"Accept": "application/json", "Authorization": authorization}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    try:
        status, document = transport(Request(origin + path, headers=headers, data=data))
    except (HTTPException, OSError, ValueError):
        raise DirectoryError("Raft directory request failed") from None
    if status != 200 or not isinstance(document, dict):
        raise DirectoryError("Raft directory request refused or malformed")
    return document


def _read_directory(environ, installation, server, transport):
    origin = _base_url(environ.get("TASKS_RAFT_API_ORIGIN", _RAFT_API_ORIGIN))
    provider = urlsplit(origin)
    client_id = environ.get("TASKS_RAFT_CLIENT_ID")
    secret = environ.get("TASKS_RAFT_CLIENT_SECRET")
    if not client_id or not secret or (provider.scheme != "https"
                                      and provider.hostname not in ("localhost", "127.0.0.1", "::1")):
        raise DirectoryError("Raft directory credentials or origin are invalid")

    basic = "Basic " + b64encode(f"{client_id}:{secret}".encode()).decode()
    lookup = _request(origin, "/api/oauth/installations/lookup", basic, transport, {"server_id": server})
    if (lookup.get("server_id"), lookup.get("installation_id")) != (server, installation):
        raise DirectoryError("Raft directory installation lookup did not match")
    token_reply = _request(origin, "/api/oauth/installation-token", basic, transport, {
        "installation_id": installation, "groups": ["agent"],
    })
    if (token_reply.get("server_id"), token_reply.get("installation_id"), token_reply.get("groups")) != (
        server, installation, ["agent"],
    ):
        raise DirectoryError("Raft directory token binding did not match")
    token = token_reply.get("access_token")
    token_type = token_reply.get("token_type")
    lifetime = token_reply.get("expires_in")
    if (not isinstance(token, str) or not _BEARER.fullmatch(token)
            or not isinstance(token_type, str) or token_type.lower() != "bearer"
            or type(lifetime) is not int or lifetime <= 0):
        raise DirectoryError("Raft directory token response is malformed")

    directory = _request(origin, "/api/app-installation/agents", f"Bearer {token}", transport)
    if directory.get("installation_id") != installation or not isinstance(directory.get("agents"), list):
        raise DirectoryError("Raft directory response did not match the installation")
    return directory["agents"]


def _activity(row):
    activity, status, runtime_kind = row.get("activity"), row.get("status"), row.get("runtime")
    if status == "active" and activity in _ACTIVE:
        return activity
    if (status in ("inactive", "stopped") and "activity" in row and activity is None
            and isinstance(runtime_kind, str) and runtime_kind and runtime_kind != "external"):
        return "inactive"
    return "unknown"


def _enrolled_owners(db, enrollments, roster, server):
    bindings = {row["subject"]: row["ledger_key"] for row in db.execute(
        "SELECT subject, ledger_key FROM board_principals WHERE server_id = ? AND kind = 'agent'", (server,)
    )}
    for project, subjects in enrollments.items():
        project_roster = roster if project == projects.DEFAULT else {}
        if ring1.private(db, project):
            for subject in sorted(subjects & bindings.keys()):
                owner = bindings[subject]
                if any(agent["ledger_key"] == owner for agent in runtime.project_agents(
                    db, project, project_roster, principal=owner
                )):
                    yield project, subject, owner
        else:
            for agent in runtime.project_agents(db, project, project_roster, principal=None):
                subject, owner = agent["subject"], agent["ledger_key"]
                if subject in subjects and bindings.get(subject) == owner:
                    yield project, subject, owner


def collect(db, environ, *, transport=_send, clock=lambda: datetime.now(timezone.utc)):
    """Poll once outside the ledger transaction. Return only coverage counts."""
    installation = environ.get(INSTALLATION_SETTING)
    if not installation:
        return None
    server = environ.get("TASKS_RAFT_SERVER_ID")
    if not _canonical_uuid(installation) or not _canonical_uuid(server):
        raise DirectoryError("Raft directory requires fixed installation and server IDs")
    enrollments = runtime.configuration(environ)
    roster = projects.parse_roster(environ.get("TASKS_PROJECT_ROSTER")) or {}
    if not enrollments:
        return None

    agents = _read_directory(environ, installation, server, transport)
    observed_at = runtime.timestamp(clock())
    run_id = str(uuid4())
    rows = [row for row in agents if isinstance(row, dict) and _canonical_uuid(row.get("id"))]
    occurrences = Counter(row["id"] for row in rows)
    activities = {row["id"]: _activity(row) for row in rows if occurrences[row["id"]] == 1}
    configured = sum(map(len, enrollments.values()))
    counts = dict(eligible=0, missing=0, duplicate=0, recorded=0, already_sampled=0)
    with tasks_storage.write(db):
        for project, subject, owner in _enrolled_owners(db, enrollments, roster, server):
            counts["eligible"] += 1
            if subject not in activities:
                counts["duplicate" if occurrences[subject] else "missing"] += 1
                continue
            recorded = runtime.record_directory(db, project, owner, observed_at, run_id, activities[subject])
            counts["recorded" if recorded else "already_sampled"] += 1
    return {"configured": configured, **counts}
