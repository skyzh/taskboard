"""Offline operator adapter. Requires a trusted host implementation; none is auto-enrolled."""
from contextlib import closing, contextmanager
from fcntl import LOCK_EX, LOCK_NB, LOCK_SH, flock
from hashlib import sha256
from pathlib import Path
import subprocess
import json
import os
import sqlite3
from tempfile import NamedTemporaryFile

from release_plan import committed_schema, require_proof, schema_hold, file_hash, staged_schema, verify_manifest


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def publish(path, record):
    # Readers observe a complete generation. Persist the rename before proceeding.
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(json.dumps(record, sort_keys=True).encode())
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Admission:
    """Each cooperating writer holds a shared lease through commit/close.

    Provision the fixed lock and initial binding separately. Missing state denies.
    The release lock serializes operators. Never replace the lease inode.
    """
    def __init__(self, layout):
        self.state = layout.database.with_suffix(".admission")
        self.lock = layout.database.with_suffix(".leases")
        self.hold = schema_hold(layout)

    def read(self):
        return json.loads(self.state.read_bytes())

    @contextmanager
    def writer(self, binding):
        with self.lock.open("rb") as lease:
            flock(lease, LOCK_SH | LOCK_NB)
            if self.hold.exists() or self.read() != {"open": binding}:
                raise RuntimeError("Writer admission closed or stale.")
            yield lease

    def drained(self):
        with self.lock.open("rb") as lease:
            flock(lease, LOCK_EX | LOCK_NB)
            return True


def fingerprint(path):
    # Disposable SQLite parity check. Include hidden rowids via physical pages.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Invalid snapshot.")
        raw = db.serialize()
        # SQLite backup changes the change counter, schema cookie and version-valid-for.
        return sha256(raw[:24] + raw[28:40] + raw[44:92] + raw[96:]).digest()


class OwnerDrain:
    """Join supervised children after the host has suppressed every restart route."""

    def __init__(self, processes, *, groups_empty, timeout=15):
        self.processes = tuple(processes)
        if not self.processes:
            raise ValueError("Supply the supervised SQLite owners.")
        # Only the manager can account for workers that outlive their parent.
        self.groups_empty = groups_empty
        self.timeout = timeout

    def stopped(self):
        return all(child.poll() is not None for child in self.processes) and self.groups_empty() is True

    def stop(self):
        for child in self.processes:
            if child.poll() is None:
                child.terminate()
        try:
            for child in self.processes:
                child.wait(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            return False
        return self.stopped()


class WriterFence:
    def __init__(self, layout, slots, host):
        self.layout, self.slots, self.host = layout, slots, host
        self.gate = Admission(layout)
        self.closed = None
        self.owner = None
        self.separate_sender = False

    def controls(self):
        # A supported installation must prove complete coverage, not just current idleness.
        for route in ("slot-pair", "sender-and-ticks", "integrations", "direct-and-queued",
                      "manager-retry", "boot-restore", "old-open-handles"):
            require_proof(self.host.coverage(route))
        return True

    def rehearse(self, previous, directory, plan):
        self.controls()
        self.require_trial(previous.name, directory.name)
        return self.host.rehearse(previous, directory, plan)

    def require_trial(self, base, candidate):
        # The host re-reads its trusted, current evidence. No agent login under exclusion.
        receipt = self.host.release_trial()
        checks = ("rollback", "context", "revision", "allowed", "denied", "teardown", "normal_route")
        if (not isinstance(receipt, dict) or receipt.get("base") != base
                or receipt.get("candidate") != candidate
                or not all(receipt.get(check) is True for check in checks)):
            raise ValueError("Require a current signed trial for this release pair.")

    def confirm_open_owner(self, marker, directory, healthy):
        """Recover a lost release receipt without closing an already-serving generation."""
        import managed_start

        binding = self.gate.read().get("open")
        if not isinstance(binding, dict) or "job_plan" not in binding or self.gate.hold.exists():
            return False
        try:
            self.gate.drained()
        except BlockingIOError:
            pass  # A lease alone cannot identify its holder.
        else:
            return False
        self.controls()
        require_proof(self.host.approved(marker))
        old, target = self.host.bindings(marker)
        plan = marker["upgrade"]
        port = marker["slots"][1]
        if (self.separate_sender or target != binding or old == binding
                or binding["schema"] != plan["target"] or binding["ledger"] != plan["identity"]
                or self.slots.generation != digest(binding)
                or self.slots.selected() != port or self.layout.current.resolve(strict=True) != directory
                or self.slots._release_file(port).read_text().strip() != marker["candidate"]):
            raise ValueError("Reconcile the active SQLite owner with the upgrade journal.")
        managed_start.preflight(self.layout.database, digest(binding))
        with self.gate.writer(binding) as lease:
            if (managed_start.identity(os.fstat(lease.fileno())) != binding["lease"]
                    or managed_start.identity(self.layout.database.stat()) != binding["ledger"]
                    or binding["roles"] != {str(port): str(directory)}
                    or binding["launcher"] != file_hash(Path(managed_start.__file__))):
                raise ValueError("Active generation no longer matches its approved files.")
            managed_start.owner_plan(binding, self.layout.database)
            require_proof(self.host.owner_drain(marker).stopped())
            require_proof(self.host.target_ready(marker, digest(binding)))
            require_proof(self.host.owner_ready(marker, binding))
            require_proof(self.host.signed_read(marker))
            if healthy is not None:
                require_proof(healthy(marker["candidate"]))
            if self.gate.read() != {"open": binding} or self.gate.hold.exists():
                raise ValueError("Owner changed during recovery.")
        return True

    def exclude(self, marker):
        # Revalidate installed control and rehearsal even after controller death.
        self.controls()
        require_proof(self.host.approved(marker))
        self.require_trial(marker["base"], marker["candidate"])
        self.key = digest(marker)
        self.closed = {"closed": self.key}
        state = self.gate.read()
        self.old, self.new = self.host.bindings(marker)
        if isinstance(self.old, dict) and isinstance(self.new, dict):
            for binding, revision in ((self.old, "source"), (self.new, "target")):
                if (not binding.get("epoch") or binding["schema"] != marker["upgrade"][revision]
                        or binding["ledger"] != marker["upgrade"]["identity"]
                        or binding["database"] != str(self.layout.database)
                        or binding["lease"] != [self.gate.lock.stat().st_dev, self.gate.lock.stat().st_ino]):
                    raise ValueError("Generation does not match the migration.")
            if self.old["epoch"] == self.new["epoch"]:
                raise ValueError("Do not reuse a generation.")
        elif (not all(isinstance(v, str) and v for v in (self.old, self.new))
                or self.old == self.new):
            raise ValueError("Distinct approved admission generations required.")
        if state not in (self.closed, {"open": self.old}, {"open": self.new}):
            raise ValueError("Conflicting writer fence.")
        if state == {"open": self.new} and committed_schema(self.layout.database) != (
                marker["upgrade"]["identity"], marker["upgrade"]["target"]):
            raise ValueError("Stale target generation.")
        if isinstance(self.new, dict) and "job_plan" in self.new:
            if self.separate_sender or not callable(getattr(self.host, "owner_ready", None)):
                raise ValueError("Use one SQLite owner with integrated health and no separate sender.")
        publish(self.gate.state, self.closed)
        require_proof(self.host.suppress_and_drain(marker))
        self.owner = None
        if isinstance(self.new, dict) and "job_plan" in self.new:
            self.owner = self.host.owner_drain(marker)
            require_proof(self.owner.stop())
        require_proof(self.require_exclusive())
        env = self.host.serving_environment(marker)
        if not isinstance(env, dict) or digest(env) != self.host.approved_environment_digest(marker):
            raise ValueError("Serving environment changed.")
        return env

    def require_exclusive(self):
        return (self.closed is not None and self.gate.read() == self.closed
                and self.gate.hold.exists() and self.gate.drained()
                and self.controls() and self.host.excluded(self.key) is True
                and (self.owner is None or self.owner.stopped()))

    def verify_backup(self, database, backup):
        require_proof(self.require_exclusive())
        if database != self.layout.database or database.samefile(backup):
            return False
        return fingerprint(database) == fingerprint(backup)

    def eligible(self, marker, directory, env):
        import managed_start
        require_proof(self.require_exclusive())
        if not isinstance(self.new, dict) or not isinstance(self.old, dict):
            raise ValueError("Require structured enrollment before DDL.")
        key = digest(self.new)
        if (self.slots.generation not in (digest(self.old), key)
                or self.key != digest(marker) or self.host.bindings(marker) != (self.old, self.new)
                or digest(env) != self.host.approved_environment_digest(marker)
                or env.get(managed_start.MODE) != "1"
                or self.new["launcher"] != file_hash(Path(managed_start.__file__))
                or directory.resolve(strict=True) != self.layout.releases / marker["candidate"]
                or self.new["roles"][str(marker["slots"][1])] != str(directory)
                or ("job_plan" not in self.new and self.new["roles"]["sender"] != str(directory))):
            raise ValueError("Unqualified target generation.")
        if "job_plan" in self.new:
            if (set(self.new["roles"]) != {str(marker["slots"][1])}
                    or managed_start.owner_plan(self.new, self.layout.database) != env.get("TASKS_JOB_PLAN")):
                raise ValueError("Require just the reviewed SQLite owner.")
        managed_start.preflight(self.layout.database, key)
        for method in ("activate_target", "signed_read", "sender_ready_paused"):
            if not callable(getattr(self.host, method, None)):
                raise ValueError("Incomplete closed probe provider.")
        require_proof(self.host.target_ready(marker, key))
        files = verify_manifest(directory, marker["candidate"])
        if any(Path(name) not in files for name in ("tasks", "tasks_managed_ready.py", "tools/checkout.py",
                "tools/migrate_database.py", "packages/server/src/taskboard_server/managed_ready_service.py")):
            raise ValueError("Missing target launch or probe code.")
        scope = Path(self.host.scope)
        if file_hash(scope) != self.new["scope"]:
            raise ValueError("Wrong paused sender configuration.")
        # Use the staged sender parser only. Never enter its dispatcher or acquire a delivery grant.
        subprocess.run([self.slots.python, "-I", "-B", "-c", """
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "tools"))
from checkout import add_packages
add_packages("client", "server")
from taskboard_server.managed_ready_service import _config
ledger, _, _, scopes = _config(Path(sys.argv[1]))
if not scopes or ledger != Path(sys.argv[2]):
    raise ValueError("Wrong board")
""", scope, self.layout.database], cwd=directory, env=env, capture_output=True, check=True, timeout=20)
        return self.require_exclusive()

    def closed_probe(self, marker, directory, env):
        require_proof(self.require_exclusive())
        report = staged_schema(self.slots, directory, "--db", self.layout.database, "--portal-reader", "check", env=env)
        if report["recorded_revision"] != marker["upgrade"]["target"]:
            raise ValueError("Closed application check returned another revision.")
        return self.require_exclusive()

    def resume(self, marker, directory, healthy):
        self.slots.generation = digest(self.new)
        self.slots.ensure_running(marker["slots"][1], directory)
        self.closed = None
        if healthy(marker["candidate"]) is not True:
            return False
        if "job_plan" in self.new:
            # The serving process owns SQLite. Never reopen its file to check readiness.
            require_proof(self.owner.stopped())
            require_proof(self.host.owner_ready(marker, self.new))
        elif committed_schema(self.layout.database) != (self.new["ledger"], self.new["schema"]):
            return False
        return (self.gate.read() == {"open": self.new}
                and self.slots.selected() == marker["slots"][1]
                and self.layout.current.resolve(strict=True) == directory
                and self.slots._release_file(marker["slots"][1]).read_text().strip() == directory.name)

    def close_again(self):
        self.closed = {"closed": self.key}
        publish(self.gate.state, self.closed)

    def reconcile_and_open(self, marker):
        require_proof(self.require_exclusive())
        target = self.layout.releases / marker["candidate"]
        port = marker["slots"][1]
        plan = marker["upgrade"]
        if (self.key != digest(marker) or self.slots.selected() != port
                or self.layout.current.resolve(strict=True) != target
                or self.slots._release_file(port).read_text() != target.name + "\n"
                or committed_schema(self.layout.database) != (plan["identity"], plan["target"])):
            raise ValueError("Target binding changed.")
        # The staged schema check ran under the same exclusion before slot selection.
        # Recheck the selected bytes and trial without contacting a serving agent.
        verify_manifest(target, marker["candidate"])
        self.require_trial(marker["base"], marker["candidate"])
        require_proof(self.host.sender_ready_paused(marker))
        require_proof(self.require_exclusive())
        if isinstance(self.new, dict):
            require_proof(self.host.activate_target(marker, digest(self.new)))
            require_proof(self.require_exclusive())
        publish(self.gate.state, {"open": self.new})
        # Admission still refuses until activate_upgrade removes the migration hold.
        return True
