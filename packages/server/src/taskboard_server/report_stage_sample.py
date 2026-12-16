"""One fixed-size aggregate for public Active Summary GETs on a pinned worker."""

from bisect import bisect_left, insort
from datetime import timedelta
from hashlib import sha256
import json
import os
import socket
from time import perf_counter_ns

from .runtime_stage_sample import WorkerSample


CAP = 30
P95_RANK = (95 * CAP + 99) // 100
CLOCKS = ("open", "execute", "fetch")
BUCKETS_MS = (1, 5, 10, 25, 50, 75, 90, 100, 110, 150, 250, 500, 1000)
EDGES = tuple(ms * 1_000_000 for ms in BUCKETS_MS)
INTERVALS = ("owner", "rank", "last", "recent")
STAGES = (*INTERVALS, "activity", "residual", "app")
LEADERS = ("owner", "rank", "activity", "residual")


class ReportTiming:
    def __init__(self, started_ns, scope):
        self.started_ns = started_ns
        self.scope = scope
        self.sql = dict.fromkeys(CLOCKS, 0)
        self.elapsed = dict.fromkeys(INTERVALS, 0)
        self.calls = dict.fromkeys(INTERVALS, 0)
        self.invalid = self.busy = self.done = False

    def begin(self):
        self.invalid |= self.busy
        self.busy = True
        return perf_counter_ns()

    def add(self, stage, started):
        delta = perf_counter_ns() - started
        self.invalid |= not self.busy or delta < 0
        self.busy = False
        self.elapsed[stage] += delta
        self.calls[stage] += 1


def empty_scope():
    return {
        "count": 0,
        "calls": dict.fromkeys(INTERVALS, 0),
        "sums_ns": dict.fromkeys(STAGES, 0),
        "hist": {key: [0] * (len(EDGES) + 1) for key in STAGES},
        "leaders": dict.fromkeys(LEADERS, 0),
        "over_100_ms_leaders": dict.fromkeys(LEADERS, 0),
    }


class ReportAggregate(WorkerSample):
    marker = "TASKBOARD_REPORT_STAGE_SAMPLE"
    first_worker_only = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.attempts = 0
        self.scopes = {"T": empty_scope(), "all": empty_scope()}
        # Keep bounded, independently sorted durations. No request records or SQL text.
        self.durations = {key: {name: [] for name in (*CLOCKS, "cursor", "database", "app")}
                          for key in self.scopes}

    def bind_incoming(self, release_root, port):
        # The ordinary active-release.json is written only after mounted health passes.
        # The operator already checked this build and sole parent under the release lock.
        receipt = self.directory / "launch.json"
        if not receipt.exists():
            raise ValueError("Reports sampling requires a checked incoming launch.")

        # Reserve time for a normal terminal aggregate before independent expiry.
        approved = self.expires_at
        self.expires_at = approved - timedelta(seconds=1)

        def incoming_commit():
            try:
                pin = json.loads(receipt.read_text(encoding="utf-8"))
                digest = sha256((release_root / "SHA256SUMS").read_bytes()).hexdigest()
                if (pin["candidate"] == digest == release_root.name and pin["port"] == port
                        and pin["slot"] == self.slot and pin["invocation"] == os.environ.get("INVOCATION_ID")
                        and pin["expires_at"] == approved.strftime("%Y-%m-%dT%H:%M:%SZ")):
                    descriptor = os.environ.pop("TASKS_REPORT_DEADLINE_FD", None)
                    if descriptor is None:
                        return None
                    with socket.socket(fileno=int(descriptor)) as channel:
                        channel.settimeout(1)
                        # This callback runs after Gunicorn forks, in the process that will sample.
                        handle = os.pidfd_open(os.getpid())
                        try:
                            socket.send_fds(channel, [b"?"], [handle])
                        finally:
                            os.close(handle)
                        if channel.recv(1) == b"1":
                            return pin["commit"]
            except (AttributeError, OSError, ValueError, TypeError, KeyError):
                pass
            return None

        self.read_release = incoming_commit

    def start(self, started_ns, scope):
        with self.lock:
            if self.timer is not None and self.within_window():
                # Count failures, in-flight reads and arrivals for a full scope until terminal.
                self.attempts = min(self.attempts + 1, 2 * CAP + 1)
                if self.scopes[scope]["count"] < CAP:
                    return ReportTiming(started_ns, scope)
        return None

    def accept(self, timing, ended_ns):
        terminal = ordinal = None
        with self.lock:
            scope = self.scopes[timing.scope]
            if self.timer is None or timing.done or scope["count"] >= CAP:
                return
            timing.done = True
            app = ended_ns - timing.started_ns
            residual = app - sum(timing.elapsed.values())
            sql = timing.sql
            if sql is not None:
                timing.invalid |= min(sql.values()) <= 0 or sum(sql.values()) > app
            if not self.within_window():
                terminal = self._finish("time_limit")
            elif timing.invalid or timing.busy or not timing.calls["owner"] or residual < 0:
                terminal = self._finish("invalid")
            else:
                values = dict(timing.elapsed, app=app, residual=residual,
                              activity=timing.elapsed["last"] + timing.elapsed["recent"])
                if sql is not None:
                    # These overlap the render stages. Do not charge them against residual.
                    clocks = dict(sql, cursor=sql["execute"] + sql["fetch"], database=sum(sql.values()), app=app)
                    for name, duration in clocks.items():
                        insort(self.durations[timing.scope][name], duration)
                scope["count"] += 1
                ordinal = sum(s["count"] for s in self.scopes.values())
                for key, count in timing.calls.items():
                    scope["calls"][key] += count
                for key, value in values.items():
                    scope["sums_ns"][key] += value
                    scope["hist"][key][bisect_left(EDGES, value)] += 1
                leader = max(LEADERS, key=values.get)
                scope["leaders"][leader] += 1
                if app > 100_000_000:
                    scope["over_100_ms_leaders"][leader] += 1
                if all(item["count"] == CAP for item in self.scopes.values()):
                    terminal = self._finish("observation_limit")
        self._emit(terminal)
        return ordinal

    def _finish(self, reason):
        if reason == "observation_limit" and self.attempts != 2 * CAP:
            reason = "extra_attempts"
        complete = {}
        for key, scope in self.scopes.items():
            scope["sql_count"] = len(self.durations[key]["database"])
            complete[key] = reason != "extra_attempts" and scope["count"] == scope["sql_count"] == CAP
        if reason == "observation_limit" and all(complete.values()):
            for key, metrics in self.durations.items():
                self.scopes[key]["p95_ns"] = {name: values[P95_RANK - 1] for name, values in metrics.items()}
        self.timer.cancel()
        self.timer = None
        return {
            "release": self.release,
            "slot": self.slot,
            "stop_reason": reason,
            "bucket_upper_ms": [*BUCKETS_MS, None],
            "complete": complete,
            "scopes": self.scopes,
        }
