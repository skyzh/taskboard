"""Bounded worker lifecycle and signed runtime-observation timing."""

from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from stat import S_IMODE
from threading import Lock, Timer
from time import monotonic, perf_counter_ns


CONFIG = "TASKS_RUNTIME_STAGE_SAMPLE"
REPORT_CONFIG = "TASKS_REPORT_STAGE_SAMPLE"
ENDPOINT = "raft_action_report-runtime-observation"
MARKER = "TASKBOARD_RUNTIME_STAGE_SAMPLE"
CLAIM = "runtime-stage-sample.claim"
MAX_SECONDS = 15 * 60
MAX_OBSERVATIONS = 120
MIN_OBSERVATIONS = 30
STAGES = ("identity_profile", "sqlite_begin", "transaction_body", "commit", "response_usage", "unattributed")
BUCKETS_MS = (500, 1000, 2000, 5000)
_FIELDS = {"release", "slot", "port", "expires_at", "claim_directory"}


def utc_now():
    return datetime.now(timezone.utc)


def unique_object(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def configuration(environment, port, read_release):
    if REPORT_CONFIG in environment:
        if CONFIG in environment:
            raise ValueError("Choose one stage sample per worker.")
        from .report_stage_sample import ReportAggregate
        return parse_sample(environment, port, read_release, REPORT_CONFIG, ReportAggregate)
    return parse_sample(environment, port, read_release, CONFIG, Aggregate)


def parse_sample(environment, port, read_release, config, factory):
    raw = environment.get(config)
    if raw is None:
        return None
    try:
        fields = json.loads(raw, object_pairs_hook=unique_object)
        if not isinstance(fields, dict) or fields.keys() != _FIELDS:
            raise ValueError
        release, slot, approved_port = fields["release"], fields["slot"], fields["port"]
        expires_at = datetime.fromisoformat(fields["expires_at"])
        directory = Path(fields["claim_directory"])
        if (not re.fullmatch(r"[0-9a-f]{40}", release) or slot not in ("A", "B")
                or type(approved_port) is not int or not 1024 <= approved_port <= 65535
                or expires_at.utcoffset() != timedelta(0) or not directory.is_absolute()):
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError(f"Use a valid bounded {config} for one exact release and slot.") from None
    if port != approved_port:
        raise ValueError(f"The listening port must match {config}.")
    return factory(release, slot, expires_at, directory, read_release)


def claim_once(directory):
    # Each separately approved sample gets a fresh, operator-owned directory.
    # The spent marker survives the request worker and service restarts.
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        if info.st_uid != os.geteuid() or S_IMODE(info.st_mode) != 0o700:
            raise PermissionError("The sample directory must be private to the serving user.")
        claim = os.open(CLAIM, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=descriptor)
        os.close(claim)
    finally:
        os.close(descriptor)


def bucket(duration_ns):
    millis = duration_ns // 1_000_000
    return sum(millis >= threshold for threshold in BUCKETS_MS)


class Timing:
    def __init__(self, started_ns):
        self.started_ns = started_ns
        self.durations = {}

    def record(self, stage, started_ns):
        self.durations[stage] = perf_counter_ns() - started_ns

    @contextmanager
    def measure(self, stage):
        started = perf_counter_ns()
        try:
            yield
        finally:
            self.record(stage, started)


@contextmanager
def measure_write(context, timing):
    # Use the existing transaction context, including its rollback on exceptions.
    with ExitStack() as stack:
        with timing.measure("sqlite_begin"):
            connection = stack.enter_context(context)
        with timing.measure("transaction_body"):
            yield connection
        commit_started = perf_counter_ns()
    timing.record("commit", commit_started)


class WorkerSample:
    marker = MARKER

    def __init__(self, release, slot, expires_at, directory, read_release):
        self.release = release
        self.slot = slot
        self.expires_at = expires_at
        self.directory = directory
        self.read_release = read_release
        self.lock = Lock()
        self.timer = None
        self.deadline = None
        self.logger = None

    def arm(self, logger):
        """Run inside the serving worker, once the selected release is pinned."""
        self.logger = logger
        opened = monotonic()
        remaining = (self.expires_at - utc_now()).total_seconds()
        if not 0 < remaining <= MAX_SECONDS or self.read_release() != self.release:
            logger.warning("Taskboard runtime stage sample did not arm for the pinned release and window.")
            return
        deadline = opened + remaining
        try:
            claim_once(self.directory)
        except OSError:
            logger.warning("Taskboard runtime stage sample could not claim its private one-use directory.")
            return
        with self.lock:
            self.deadline = deadline
            self.timer = Timer(max(0, deadline - monotonic()), self.stop, args=("time_limit",))
            self.timer.daemon = True
            self.timer.start()

    def within_window(self):
        return monotonic() < self.deadline and utc_now() < self.expires_at

    def stop(self, reason="worker_exit"):
        with self.lock:
            terminal = self._finish(reason) if self.timer is not None else None
        self._emit(terminal)

    def _emit(self, terminal):
        if terminal is not None:
            try:
                self.logger.warning("%s %s", self.marker, json.dumps(terminal, separators=(",", ":")))
            except OSError:
                # A missing terminal aggregate leaves the sample inconclusive.
                pass


class Aggregate(WorkerSample):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.accepted = 0
        self.slow = 0
        self.app_counts = [0] * (len(BUCKETS_MS) + 1)
        self.stage_counts = {stage: self.app_counts.copy() for stage in STAGES}
        self.slow_largest = dict.fromkeys(STAGES, 0)
        self.usage_measured = 0

    def start(self, started_ns):
        if self.timer is not None and self.within_window():
            return Timing(started_ns)
        return None

    def accept(self, timing, ended_ns):
        terminal = None
        with self.lock:
            if self.timer is None:
                return
            if not self.within_window():
                terminal = self._finish("time_limit")
            else:
                duration = ended_ns - timing.started_ns
                measured = timing.durations
                stages = {stage: measured.get(stage, 0) for stage in STAGES}
                stages["unattributed"] = max(0, duration - sum(stages.values()))
                self.accepted += 1
                self.usage_measured += "response_usage" in measured
                app_bucket = bucket(duration)
                self.app_counts[app_bucket] += 1
                for stage, elapsed in stages.items():
                    self.stage_counts[stage][bucket(elapsed)] += 1
                if app_bucket:
                    self.slow += 1
                    self.slow_largest[max(stages, key=stages.get)] += 1
                if self.accepted == MAX_OBSERVATIONS:
                    terminal = self._finish("observation_limit")
        self._emit(terminal)

    def _finish(self, reason):
        self.timer.cancel()
        self.timer = None
        return {
            "release": self.release,
            "slot": self.slot,
            "stop_reason": reason,
            "accepted": self.accepted,
            "slow": self.slow,
            "minimum_met": reason != "worker_exit" and self.accepted >= MIN_OBSERVATIONS and self.slow > 0,
            "bucket_upper_ms": [*BUCKETS_MS, None],
            "app": self.app_counts,
            "stages": self.stage_counts,
            "slow_largest_stage": self.slow_largest,
            "usage_measured": self.usage_measured,
        }
