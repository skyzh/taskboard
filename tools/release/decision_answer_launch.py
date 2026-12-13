"""Consume an attended Edit answer grant for one checked candidate startup."""

from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import sys
from tempfile import TemporaryDirectory


FLAG = "TASKS_DECISION_ANSWER_EDITS"
SHIM = Path("tools/release/decision_answer_launch.py")
STARTUP_REPLY_TIMEOUT = 55
CLAIM_TIMEOUT = 3
_USER_RUNTIME_ROOT = Path("/run/user")


@dataclass(frozen=True)
class DecisionAnswerLaunch:
    decision_event: int
    commit: str
    tree: str
    parent: str
    base: str
    port: int
    unit: str
    expires_at: str

    @classmethod
    def read(cls, path):
        with open(path, encoding="utf-8", opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("The attended Edit answer grant must be private and owned by the operator.")
            value = json.load(source)
        if not isinstance(value, dict) or value.keys() != {field.name for field in fields(cls)}:
            raise ValueError("Provide the exact attended launch grant fields.")
        grant = cls(**value)
        if (type(grant.decision_event) is not int or grant.decision_event < 1
                or type(grant.port) is not int or not 1024 <= grant.port <= 65535
                or not isinstance(grant.unit, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*\.service", grant.unit)
                or not all(isinstance(item, str) and re.fullmatch(r"[0-9a-f]{40}", item)
                           for item in (grant.commit, grant.tree, grant.parent))
                or not isinstance(grant.base, str) or not re.fullmatch(r"[0-9a-f]{64}", grant.base)):
            raise ValueError("Provide the exact attended decision, Git IDs, manifest and configured slot.")
        grant.require_open()
        return grant

    def require_open(self):
        if not deadline_open(self.expires_at):
            raise ValueError("The attended Edit answer launch deadline has expired or is invalid.")

    def claim(self, records, candidate, identity):
        invocation, pid = identity
        data = {**asdict(self), "candidate": candidate, "invocation": invocation, "pid": pid,
                "claimed_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds")}
        directory = os.open(records, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(directory)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                return False
            fd = os.open(f"decision-answer-launch-{self.decision_event}.json",
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
            with os.fdopen(fd, "w", encoding="utf-8") as receipt:
                json.dump(data, receipt)
                receipt.write("\n")
                receipt.flush()
                os.fsync(receipt.fileno())
            os.fsync(directory)
        finally:
            os.close(directory)
        return True


def deadline_open(expires_at):
    if not isinstance(expires_at, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", expires_at):
        return False
    try:
        return datetime.now(timezone.utc) < datetime.fromisoformat(expires_at)
    except ValueError:
        return False


def peer_identity(connection):
    pid, uid, _ = struct.unpack(
        "iII", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("iII")),
    )
    return pid, uid


@contextmanager
def attended_socket():
    uid = os.getuid()
    # The slot and its launcher share the systemd user's runtime directory under PrivateTmp.
    runtime = _USER_RUNTIME_ROOT / str(uid)
    info = runtime.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077:
        raise PermissionError("The attended Edit answer launch needs the service user's private runtime directory.")
    with TemporaryDirectory(prefix="tasks-answer-", dir=runtime) as directory, socket.socket(socket.AF_UNIX) as server:
        address = str(Path(directory) / "launch")
        server.bind(address)
        server.settimeout(CLAIM_TIMEOUT)
        server.listen(1)
        yield server, address


def accept_claim(server, first, current, grant, records, candidate, *, diagnostic=None, before_claim=None):
    if first is None:
        return "initial_identity_unavailable"
    stage = "accept_peer"
    try:
        with server.accept()[0] as connection:
            connection.settimeout(CLAIM_TIMEOUT)
            invocation, pid = first
            stage = "verify_peer"
            with connection.makefile("rb") as request:
                if (peer_identity(connection) != (pid, os.getuid())
                        or request.readline(34) != invocation.encode("ascii") + b"\n"):
                    return "peer_identity_mismatch"
                if before_claim is not None:
                    before_claim()
                stage = "verify_initial_process"
                if current() != first:
                    return "initial_identity_changed"
                if not deadline_open(grant.expires_at):
                    return "expired"
                stage = "save_claim"
                if not grant.claim(records, candidate, first):
                    return "claim_not_saved"
                stage = "send_acknowledgment"
                connection.sendall(b"1")
                stage = "read_acknowledgment"
                return "confirmed" if request.read(1) == b"1" else "child_unconfirmed"
    except (AttributeError, OSError) as error:
        if diagnostic is not None:
            diagnostic["stage"] = stage
            if isinstance(error, OSError) and type(error.errno) is int:
                diagnostic["errno"] = error.errno
        # Missing kernel identity, a lost attendant, or an unrecorded claim defaults off.
        return "already_consumed" if isinstance(error, FileExistsError) else "claim_unavailable"


def request_claim(address, expires_at, invocation):
    if not invocation or not re.fullmatch(r"[0-9a-f]{32}", invocation) or not deadline_open(expires_at):
        return False
    try:
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(STARTUP_REPLY_TIMEOUT)
            connection.connect(address)
            connection.sendall(invocation.encode("ascii") + b"\n")
            if connection.recv(1) != b"1" or not deadline_open(expires_at):
                return False
            connection.sendall(b"1")
            return True
    except OSError:
        return False


def exec_slot(address, expires_at, argv, *, execve=os.execve):
    env = os.environ.copy()
    env.pop(FLAG, None)
    # request_claim checks the final deadline before acknowledging its environment choice.
    if request_claim(address, expires_at, env.get("INVOCATION_ID")):
        env[FLAG] = "1"
    execve(sys.executable, [sys.executable, "-B", *argv], env)


if __name__ == "__main__":
    exec_slot(sys.argv[1], sys.argv[2], sys.argv[3:])
