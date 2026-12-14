"""Short, operator-enabled Ongoing trace for one dev browser viewer."""

from datetime import datetime, timedelta, timezone
import json
import re
from threading import Lock, Timer

from flask import jsonify, request
from werkzeug.exceptions import BadRequest, Forbidden, NotFound, TooManyRequests

NUMBERS = {"seq", "ms", "generation", "request", "page_index", "filter_bits"}
ROWS = {"added", "removed", "visible"}
SOURCES = ("tasks", "outcomes", "goals", "schedules", "view")
PHASES = ("start", "receive", "apply", "stale", "abort", "error", "commit")


def now():
    return datetime.now(timezone.utc)


def counter(value):
    return type(value) is int and 0 <= value < 2**53


def valid(event):
    if not isinstance(event, dict) or event.keys() - NUMBERS - ROWS - {"source", "phase"}:
        return False
    return (event.get("source") in SOURCES and event.get("phase") in PHASES
            and all(counter(event.get(key)) for key in NUMBERS)
            and all(isinstance(event[key], list) and len(event[key]) <= 256 and all(map(counter, event[key]))
                    for key in ROWS & event.keys()))


def configure(raw, base, server, release):
    if not raw:
        return None
    try:
        fields = json.loads(raw)
        expires = datetime.fromisoformat(fields["expires_at"])
        if (fields["board_url"] == base and server and fields["server_id"] == server
                and isinstance(fields["viewer_subject"], str) and fields["viewer_subject"]
                and re.fullmatch("[0-9a-f]{40}", fields["build"]) and fields["build"] == release()
                and expires.utcoffset() == timedelta() and timedelta() < expires - now() <= timedelta(minutes=15)):
            return Trace(fields["viewer_subject"], fields["build"], expires)
    except (ValueError, TypeError, KeyError):
        pass
    return None


class Trace:
    def __init__(self, viewer, build, expires):
        self.viewer = viewer
        self.build = build
        self.expires = expires
        self.lock = Lock()
        self.batches = []
        self.remaining = 1024

    def clear(self):
        with self.lock:
            self.batches.clear()
            self.remaining = 0

    def allowed(self, raft, host):
        if request.host != host or now() >= self.expires:
            return False
        identity = raft.identity()
        return bool(identity and identity.kind == "human" and identity.subject == self.viewer
                    and raft.browser_session_binding())

    def handle(self, origin):
        if request.method == "POST":
            if request.headers.get("Origin") != origin:
                raise Forbidden()
            request.max_content_length = 16384
            batch = request.get_json(silent=True)
            if (not isinstance(batch, dict) or batch.keys() != {"page", "build", "events"}
                    or not isinstance(batch["page"], str) or not re.fullmatch("[0-9a-f]{32}", batch["page"])
                    or batch["build"] != self.build or not isinstance(batch["events"], list)
                    or not 1 <= len(batch["events"]) <= 32 or not all(map(valid, batch["events"]))):
                raise BadRequest()
        with self.lock:
            seconds = (self.expires - now()).total_seconds()
            if seconds <= 0:
                raise NotFound()
            if request.method != "POST":
                response = jsonify(batches=self.batches)
                response.cache_control.no_store = True
                return response
            if len(batch["events"]) > self.remaining:
                raise TooManyRequests()
            if not self.batches:
                # Start only in the serving worker, never in the pre-fork parent.
                timer = Timer(seconds, self.clear)
                timer.daemon = True
                timer.start()
            self.remaining -= len(batch["events"])
            self.batches.append(batch)
        return "", 204
