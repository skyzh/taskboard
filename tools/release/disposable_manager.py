"""Explicit disposable Linux CI only. Never operate on existing Taskboard units."""
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4


def run(*args):
    return subprocess.run(args, check=True, timeout=20, text=True, capture_output=True).stdout


def ctl(*args):
    return run("systemctl", "--user", "--no-pager", *args)


def wait_for(predicate, reason):
    deadline = time.monotonic() + 15
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(reason)
        time.sleep(.1)


def group(unit):
    path = ctl("show", "-p", "ControlGroup", "--value", unit).strip()
    if not path.startswith("/") or Path(path).name != unit:
        raise AssertionError("Missing synthetic unit cgroup")
    return Path("/sys/fs/cgroup") / path[1:]


def populated(path):
    try:
        fields = dict(line.split() for line in (path / "cgroup.events").read_text().splitlines())
    except FileNotFoundError:
        if path.exists():
            raise
        return False
    return fields["populated"] != "0"


# Synthetic prior launchers consult the test hold on every queued start or retry.
# A real legacy unit cannot be assumed to implement this contract.
OLD = """
from pathlib import Path
import os, sqlite3, sys, time
db, hold, flag = map(Path, sys.argv[1:])
if hold.exists():
    flag.with_suffix('.denied').write_text(str(os.getpid()))
    sys.exit(0)
conn = sqlite3.connect(db)
conn.execute('SELECT 1 FROM tasks').fetchone()
flag.write_text(str(os.getpid()))
while not flag.with_suffix('.fail').exists():
    time.sleep(.05)
sys.exit(1)
"""


class DisposableManager:
    def __init__(self, case, database):
        if (sys.platform != "linux" or os.getuid() == 0
                or not Path("/sys/fs/cgroup/cgroup.controllers").is_file()):
            raise RuntimeError("Requires disposable unprivileged Linux user systemd and cgroup v2")
        ctl("list-jobs", "--no-legend")
        self.database = database
        self.prefix = "sre512-" + uuid4().hex
        self.units = [self.prefix + "-" + name + ".service" for name in ("a", "b", "sender")]
        self.new = self.prefix + "-owner.service"
        self.root = database.parent
        self.hold = self.root / "legacy.closed"
        self.groups = {}
        self.epoch = 0
        case.addCleanup(self.cleanup)

    def cleanup(self):
        for unit in [self.new, *self.units]:
            if self.loaded(unit):
                ctl("stop", unit)
        wait_for(lambda: self.groups_empty() and not self.loaded(self.new), "unit cleanup failed")

    def loaded(self, unit):
        return bool(ctl("list-units", "--all", "--plain", "--no-legend", unit).strip())

    def groups_empty(self):
        return all(not populated(path) for path in self.groups.values())

    def excluded(self):
        jobs = ctl("list-jobs", "--no-legend").split()
        return (self.hold.is_file() and len(self.groups) == len(self.units)
                and self.groups_empty() and all(u not in jobs and not self.loaded(u) for u in self.units))

    def launch(self, unit, flag, *, queued=False):
        run("systemd-run", "--user", "--collect", "--unit=" + unit, *(["--no-block"] if queued else []),
            "--property=Type=exec",
            "--property=Restart=on-failure", "--property=RestartSec=250ms",
            sys.executable, "-IB", "-c", OLD, self.database, self.hold, flag)

    def suppress(self):
        if self.hold.exists():
            return self.excluded()
        for u in self.units:
            flag = self.root / u
            self.launch(u, flag)
            wait_for(flag.exists, "legacy unit did not open fixture")
            self.groups[u] = group(u)
            if not populated(self.groups[u]):
                raise AssertionError("legacy unit was not supervised")
        self.hold.touch(exist_ok=False)
        # Observe actual automatic retries before allowing any migration.
        for u in self.units:
            (self.root / u).with_suffix(".fail").touch()
        self.verify_denied([self.root / u for u in self.units])
        return True

    def verify_denied(self, flags):
        for flag in flags:
            wait_for(flag.with_suffix(".denied").exists, "restart did not reach guard")
        wait_for(self.excluded, "pending start or occupied legacy cgroup")

    def challenge(self):
        self.epoch += 1
        flags = []
        for u in self.units:
            flag = self.root / (str(self.epoch) + "-" + u)
            flags.append(flag)
            self.launch(u, flag, queued=True)
        self.verify_denied(flags)
        if any(p.exists() for p in flags):
            raise AssertionError("legacy owner reopened the ledger")

    def start(self, case, args, cwd, env, log):
        if not self.excluded():
            raise AssertionError("old owner not drained")
        child = subprocess.Popen(["systemd-run", "--user", "--collect", "--wait", "--unit="+self.new,
                                  "--working-directory="+str(cwd), "--property=Type=exec",
                                  "/usr/bin/env", "-i", *(f"{k}={v}" for k,v in env.items()), *args],
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        case.addCleanup(child.wait, timeout=20)
        case.addCleanup(self.cleanup)
        return child

    def owns(self, pid):
        path = group(self.new)
        return (self.excluded() and populated(path)
                and str(pid) in (path / "cgroup.procs").read_text().split())
