"""Read-only presence for one sender board via the Raft agent API."""

from http.client import HTTPException, HTTPSConnection
import json
import os
from threading import Lock
from time import monotonic
from urllib.parse import urlencode

from taskboard_server.ready_wake_operator import _private_file, _read_token


def _profile(server):
    path = os.environ.get("TASKBOARD_RAFT_AGENT_CREDENTIAL_FILE")
    if not path or not os.path.isabs(path):
        raise ValueError("Supply the private sender profile path.")
    profile = json.loads(_read_token(_private_file(path)))
    if not (isinstance(profile, dict) and profile.get("schemaVersion") == 1
            and profile.get("serverUrl") in ("https://api.raft.build", "https://api.raft.build/")
            and profile.get("serverId") == server and isinstance(profile.get("agentId"), str)
            and profile["agentId"] and isinstance(profile.get("apiKey"), str)
            and profile["apiKey"].startswith("sk_agent_") and profile["apiKey"].isprintable()
            and isinstance(profile.get("scopes"), list) and "read" in profile["scopes"]):
        raise ValueError("Invalid sender profile binding.")
    return profile["agentId"], profile["apiKey"]


def _get(route, key):
    connection = HTTPSConnection("api.raft.build", timeout=5)
    try:
        connection.request("GET", "/internal/agent-api/" + route,
                           headers={"Authorization": "Bearer " + key, "Accept": "application/json"})
        response = connection.getresponse()
        limit = 4 * 1024 * 1024
        raw = response.read(limit + 1)
        if response.status == 200 and len(raw) <= limit:
            document = json.loads(raw)
            if isinstance(document, dict):
                return document
    except (HTTPException, ValueError, RecursionError):
        pass
    finally:
        connection.close()
    raise ValueError("Raft agent read failed.")


class BoardPresence:
    def __init__(self, server, agent, key, counts=None, *, clock=monotonic):
        self.server, self.agent, self.key = server, agent, key
        self.counts, self.clock = counts, clock
        self.lock = Lock()
        self.until = 0
        self.rows = {}
        self.coverage = {}

    def track(self, handle, subject):
        with self.lock:
            tracker = WakeCoverage(self.counts, self.clock)
            if subject not in self.coverage:
                self.counts.add("wake_trackers")
            self.coverage[subject] = handle.casefold(), tracker
            return tracker

    @classmethod
    def open(cls, server, slug, counts=None):
        agent, key = _profile(server)
        if counts:
            counts.add("context_reads")
        context = _get("context", key)
        if (context["server"]["id"], context["server"]["slug"], context["agent"]["id"]) != (server, slug, agent):
            raise ValueError("Raft must resolve the enrolled sender and server.")
        return cls(server, agent, key, counts, clock=monotonic)

    def _snapshot(self):
        if self.counts:
            self.counts.add("presence_reads")
        data = _get("server", self.key)
        runtime = data["runtimeContext"]
        if (runtime["serverId"], runtime["agentId"]) != (self.server, self.agent) or not isinstance(data["agents"], list):
            raise ValueError("Raft board identity changed.")
        rows = {}
        for row in data["agents"]:
            if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                continue
            name = row["name"].casefold()
            state = "unknown"
            if name in rows:
                # Ambiguous names are neither an ID match nor a missing ID.
                rows[name] = "unknown", ""
                continue
            if row.get("status") == "active" and row.get("activity") == "online":
                detail = row.get("activityDetail")
                if detail == "Idle":
                    state = "idle"
                elif detail in (None, ""):
                    state = "online"
            rows[name] = state, row.get("id")
        return rows

    def read(self, handle, subject, *, fresh=False, allow_online=False):
        with self.lock:
            if fresh or self.clock() >= self.until:
                if self.coverage:
                    started = self.clock()
                try:
                    self.rows = self._snapshot()
                except (OSError, ValueError, KeyError, TypeError):
                    self.rows = {}
                    if self.counts:
                        self.counts.add("presence_failures")
                # Share ordinary observations within half the ten-second poll.
                # Never reuse an observation for final authorization.
                observed_at = self.clock()
                self.until = observed_at + 5
                for recipient, (name, tracker) in self.coverage.items():
                    tracker.observe(started, observed_at, self.rows.get(name), recipient)
            state, observed = self.rows.get(handle.casefold(), ("unknown", None))
        if state == "unknown" or (state == "online" and not allow_online):
            return "unknown"
        # The SDK's server list guarantees name but not ID. Never borrow
        # Idle credit from another subject, even for an intermediate sample.
        if observed is None:
            if self.counts:
                self.counts.add("profile_reads")
            try:
                profile = _get("profile?" + urlencode({"target": "@" + handle}), self.key)
                if (profile.get("kind") != "agent" or profile.get("status") != "active"
                        or profile.get("deletedAt") is not None or not isinstance(profile.get("name"), str)
                        or profile["name"].casefold() != handle.casefold()):
                    return "unknown"
                observed = profile.get("id")
            except (OSError, ValueError, KeyError, TypeError):
                return "unknown"
        return state if observed == subject else "unknown"


class WakeCoverage:
    """Process-local observation only. Never supplies a delivery decision."""

    def __init__(self, counts, clock):
        self.counts, self.clock = counts, clock
        self.lock = Lock()
        self.pending = False
        self.first = self.last = self.lead = None
        self.since = clock()

    def _invalidate(self):
        if self.first is not None:
            self.counts.add("wake_invalidations")
        self.first = self.last = self.lead = None

    def reset(self):
        with self.lock:
            self.since = self.clock()
            self._invalidate()
            if self.pending:
                self.counts.add("wake_unknown")
                self.pending = False

    def observe(self, started, at, row, subject):
        with self.lock:
            if started < self.since:
                return
            if row is not None:
                if row[1] is None:
                    self.counts.add("wake_id_missing")
                elif subject and row[1] == subject:
                    self.counts.add("wake_id_matches")
            if not subject or row != ("idle", subject):
                self.counts.add("wake_unusable")
                self._invalidate()
                return
            if self.last is not None and at - self.last >= 20:
                self._invalidate()
            if self.first is None:
                self.first = at
            self.last = at
            self.counts.add("wake_observations")

    def begin(self):
        with self.lock:
            if self.pending:
                return
            self.pending = True
            self.counts.add("wake_cold")
            # A cache hit never extends observed time. Round down to whole polls.
            if self.last is not None and self.clock() - self.last < 5:
                self.lead = min(30, int((self.last - self.first) // 10) * 10)

    def finish(self, eligible):
        with self.lock:
            if not self.pending:
                return
            self.pending = False
            if not eligible:
                self.counts.add("wake_veto")
            elif self.lead is None:
                self.counts.add("wake_unknown")
            else:
                self.counts.add("wake_eligible")
                self.counts.add("wake_potential_seconds", self.lead)
            self.lead = None
