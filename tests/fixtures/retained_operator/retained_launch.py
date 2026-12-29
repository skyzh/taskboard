"""Retained worker entry for one independently pinned operator generation."""
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory

from release_plan import ReleaseRejected, verify_manifest, write_json

APPROVAL = None  # independent (generation, digest, private record path)
PRIOR = None
PORT = 4398


def require(condition):
    if not condition:
        raise ReleaseRejected("Retained launch evidence unavailable.", "retained")


def read(release=None, ledger=None):
    require(APPROVAL is not None)
    generation, digest, path = APPROVAL
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        require(not path.is_symlink() and stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600)
        data = stream.read()
    require(sha256(data).hexdigest() == digest)
    record = json.loads(data)
    if release is None:
        release = Path(record["release"])
    require(record["generation"] == generation and record["port"] == PORT
            and release == Path(record["release"]) == release.resolve(strict=True))
    require(record["manifest"] == release.name and record["prior"] == PRIOR)
    verify_manifest(release, release.name)
    paths = [Path(p) for p in record["stores"]]
    pins = record["binding"].split(",")
    require(len(paths) == 3 and len(pins) == 5 and len(set(pins[:3])) == 3)
    require(ledger is None or paths[0] == ledger)
    for store, pin in zip(paths, pins[:3]):
        info = store.stat()
        require(store.resolve(strict=True) == store and stat.S_ISREG(info.st_mode)
                and pin == f"{info.st_dev}:{info.st_ino}")
    return record


def state(name):
    return APPROVAL[2].with_name("retained-" + name)


def pin(record):
    return [*APPROVAL[:2], record["manifest"], PORT, record["unit"], PRIOR]


def checked_pin(record):
    pending = state("pending")
    selected = state("selected")
    port = Path(record["selector"]).read_text().strip()
    require(port in ("4397", str(PORT)))
    if pending.exists():
        require(json.loads(pending.read_bytes()) == pin(record))
    if selected.exists():
        require(port == str(PORT) and json.loads(selected.read_bytes()) == pin(record))
    require(pending.exists() or selected.exists())


def stamp(pid):
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    require(fields[0] not in ("Z", "X"))
    return [pid, fields[19]]


def process_ids():
    return os.getppid(), os.getpid()


def children_of(master):
    return Path(f"/proc/{master}/task/{master}/children").read_text().split()


def boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def identity(record, invocation, master, worker):
    require(len(invocation) == 32 and int(invocation, 16) != 0)
    boot = boot_id()
    return [*pin(record), boot, invocation, stamp(master), stamp(worker)]


def publish():
    record = read(Path.cwd())
    checked_pin(record)
    write_json(state("worker"), identity(record, os.environ["INVOCATION_ID"], *process_ids()))


def proof(slots, release):
    record = read(release, slots.ledger)
    checked_pin(record)
    master = slots.pinned_pid(PORT, release)
    invocation = slots._systemctl("show", record["unit"], "--property=InvocationID", "--value").stdout.strip()
    children = children_of(master)
    require(len(children) == 1)
    expected = identity(record, invocation, master, int(children[0]))
    require(json.loads(state("worker").read_bytes()) == expected)
    return expected


def run(release, digest, serve):
    record = read(release)
    require(digest == APPROVAL[1])
    checked_pin(record)
    with TemporaryDirectory() as folder:
        policy = Path(folder) / "policy"
        policy.write_text(json.dumps(record["policy"], allow_nan=False))
        policy.chmod(0o600)
        return serve(Path(record["stores"][0]), "127.0.0.1", PORT, local_readonly=False, portal_reader=True,
                     websocket_revisions=True, validate_retained=record["binding"], retained_policy=policy,
                     retained_worker_validated=publish)
