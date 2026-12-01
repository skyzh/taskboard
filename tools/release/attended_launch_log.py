"""Bounded, owner-only diagnostics for an explicitly opted-in attended launch."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import sys


_SSD = Path("/srv/ssd")
_DIRECTORY = Path("private-portal/tasks/logs/stdio")
_NAME = "taskboard-attended-launch.jsonl"
_MAX_BYTES = 16 * 1024
_INVOCATION = re.compile(r"[0-9a-f]{32}")


def _open_log(directory):
    descriptor = os.open(_NAME, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                         mode=0o600, dir_fd=directory)
    stream = os.fdopen(descriptor, "ab")
    info = os.fstat(descriptor)
    if not (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1):
        stream.close()
        raise PermissionError("Attended launch diagnostics need a private regular log.")
    return stream, info.st_size


def _append(record):
    if not _SSD.is_mount():
        raise OSError("Attended launch log mount unavailable.")
    descriptor = os.open(_SSD / _DIRECTORY, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        if (info.st_dev != _SSD.stat().st_dev or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise PermissionError("Attended launch diagnostics need the private SSD directory.")
        row = (json.dumps(record, separators=(",", ":")) + "\n").encode("ascii")
        # The attended deployment already serializes launches. Rotate closed files only.
        stream, size = _open_log(descriptor)
        if size + len(row) > _MAX_BYTES:
            stream.close()
            os.replace(_NAME, _NAME + ".1", src_dir_fd=descriptor, dst_dir_fd=descriptor)
            stream, _ = _open_log(descriptor)
        with stream:
            stream.write(row)
    finally:
        os.close(descriptor)


@contextmanager
def capture_attended_launch():
    diagnostic = {"stage": "prepare_socket", "outcome": "launch_failed"}
    try:
        yield diagnostic
    except OSError as error:
        if type(error.errno) is int:
            diagnostic.setdefault("errno", error.errno)
        raise
    finally:
        invocation = os.environ.get("INVOCATION_ID", "")
        if os.environ.get("TASKBOARD_ATTENDED_LAUNCH_LOG") == "1" and _INVOCATION.fullmatch(invocation):
            record = {
                "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "invocation": invocation,
                **diagnostic,
            }
            try:
                _append(record)
            except OSError:
                try:
                    print("Taskboard attended launch SSD diagnostic unavailable.", file=sys.stderr, flush=True)
                except OSError:
                    pass
