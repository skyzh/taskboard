"""Optional, time-bounded status receipts for the snapshot installer."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import re
import sys

from tasks_release_info import release_info


CONFIG = "TASKS_INSTALLER_WITNESS"
PREFIX = "TASKBOARD_INSTALLER_WITNESS "
INSTALLER_PATH = "/tasks/api/v1/raft/install-codex-snapshot"
_FIELDS = {"run_id", "release", "expires_at"}
_RUN_ID = re.compile(r"[0-9a-f]{32}")
_RELEASE = re.compile(r"[0-9a-f]{40}")
_STATUS = re.compile(r"[1-5][0-9]{2} ")


def _utc_now():
    return datetime.now(timezone.utc)


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def configuration(environment, release_source, *, clock=_utc_now):
    raw = environment.get(CONFIG)
    if raw is None:
        return None
    try:
        fields = json.loads(raw, object_pairs_hook=_unique_fields)
        if not isinstance(fields, dict) or fields.keys() != _FIELDS:
            raise ValueError
        if not _RUN_ID.fullmatch(fields["run_id"]) or not _RELEASE.fullmatch(fields["release"]):
            raise ValueError
        expires_at = datetime.fromisoformat(fields["expires_at"])
        if expires_at.utcoffset() != timedelta(0) or not timedelta(0) < expires_at - clock() <= timedelta(seconds=90):
            raise ValueError
        if release_info(release_source)["commit"] != fields["release"]:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError(f"Use a valid bounded {CONFIG} for the exact mounted release.") from None
    return InstallerWitness(fields["run_id"], fields["release"], expires_at, clock)


class InstallerWitness:
    def __init__(self, run_id, release, expires_at, clock):
        self.run_id = run_id
        self.release = release
        self.expires_at = expires_at
        self.clock = clock
        self.started = False

    def _emit(self, kind, **fields):
        receipt = {"kind": kind, "run_id": self.run_id, **fields}
        sys.stdout.write(PREFIX + json.dumps(receipt, separators=(",", ":")) + "\n")
        sys.stdout.flush()

    def begin(self, _server=None):
        if not self.started and self.clock() < self.expires_at:
            self._emit("begin", release=self.release)
            self.started = True

    def end(self, _server=None):
        if self.started and self.clock() < self.expires_at:
            self._emit("end", release=self.release)
        self.started = False

    @contextmanager
    def serving(self):
        self.begin()
        try:
            yield
        finally:
            self.end()

    def wrap(self, app):
        def witnessed(environ, start_response):
            path = environ.get("SCRIPT_NAME", "") + environ["PATH_INFO"]
            if environ["REQUEST_METHOD"] != "POST" or path != INSTALLER_PATH or not self.started:
                return app(environ, start_response)

            def reply(status, headers, exc_info=None):
                result = start_response(status, headers, exc_info)
                if self.started and self.clock() < self.expires_at and _STATUS.match(status):
                    self._emit("request", method="POST", path=INSTALLER_PATH, status=int(status[:3]))
                return result

            return app(environ, reply)

        return witnessed
