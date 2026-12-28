"""Standalone synthetic supervisor rehearsal. No arguments means no manager access."""
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

# The pinned child is started with -I, so import only from this reviewed directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import journal_reader
from journal_reader import Unsupported, Failure

BASE = "0d6051d590168297971d5d180d2bf750b6bd7b94"
POLICY = ("Restart=on-failure", "RestartSec=5s", "StartLimitIntervalSec=2min",
          "StartLimitBurst=5", "StartLimitAction=none", "TimeoutStopSec=15s")
INPUTS = ("mode", "approval", "selected", "policy")
VALID = b'{"synthetic":true}\n'
INVALID = b'{"synthetic":false}\n'


# Exact public reason strings only. Never include argv, host values or command output.
UTILITIES = ("systemctl", "systemd-run", "journalctl", "busctl")
COMMANDS = ("version", "list-units", "list-jobs", "launch", "attest", "exit-state")
UNSUPPORTED = {
    *journal_reader.BUS_REASONS,
    "runner.mode", "runner.platform", "runner.root", "runner.actions", "runner.hosted",
    *("missing." + name for name in UTILITIES),
    *(stage + "." + cause for stage in COMMANDS for cause in ("unavailable", "timeout", "nonzero")),
    "relaunch.unavailable", "relaunch.timeout", "attest.missing-id", "rows.missing-id",
    "journal denied", "journal visibility unproven", "journal discontinuous",
    "journal event missing", "journal warning only", "journal invocation unverified",
    "journal reader unavailable", "manager identity unverified", "manager owner unverified",
    "boot identity unverified", "missing recovery exit evidence",
}
FAILED = {
    "relaunch.nonzero", "journal reader forced cleanup", "journal reader cleanup unverified",
    "duplicate manager denial", "duplicate control", "inconsistent manager evidence",
    "unrelated or early manager denial", "cleanup could not be verified",
    "forced cleanup after recovery", "rehearsal deadline reached",
}


def public_reason(status, reason):
    allowed = UNSUPPORTED if status == "unsupported" else FAILED
    return reason if reason in allowed else "other probe " + status


def require(ok, message):
    if not ok:
        raise Failure(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def checks(root):
    result = {}
    for key in INPUTS:
        try:
            result[key] = digest((root / key).read_bytes())
        except FileNotFoundError:
            result[key] = None
    return result


def seed(root):
    pin = digest(b"synthetic release")
    values = (b"retained", (pin + ":" + digest(VALID)).encode(), pin.encode(), VALID)
    for name, data in zip(INPUTS, values):
        (root / name).write_bytes(data)
    for name in ("ledger", "sessions-a", "sessions-b"):
        (root / name).write_text("synthetic " + name)
    return checks(root)


def stores(root):
    return [(p.stat().st_dev, p.stat().st_ino, digest(p.read_bytes()))
            for p in (root / k for k in ("ledger", "sessions-a", "sessions-b"))]


def probe(root, expected, invocation):
    actual = checks(root)
    return dict(invocation=invocation, pid=os.getpid(), at=time.monotonic(),
                expected=expected, actual=actual, ready=actual == expected)


def child(args):
    root = Path.cwd()
    expected = dict(zip(INPUTS, args, strict=True))
    row = probe(root, expected, os.environ.get("INVOCATION_ID", ""))
    with (root / "events").open("a") as f:
        f.write(json.dumps(row) + "\n")
    if not row["ready"]:
        return 3
    # Leave the ready process observable until the controller acknowledges it.
    until = time.monotonic() + 35
    while time.monotonic() < until:
        if (root / "finish").exists():
            return 0
        if checks(root) != expected:
            return 3
        time.sleep(.1)
    return 4


def validate(rows, expected, recovered=False):
    require(len(rows) == (6 if recovered else 5), "unexpected invocation count")
    seen = set()
    for i, row in enumerate(rows):
        ident = row["invocation"]
        if not ident:
            raise Unsupported("rows.missing-id")
        require(re.fullmatch("[0-9a-f]{32}", ident) and ident not in seen,
                "invalid or repeated invocation")
        seen.add(ident)
        valid = i in (0, 5)
        want = expected if valid else dict(expected, policy=digest(INVALID))
        require(row["expected"] == expected and row["actual"] == want
                and row["ready"] is valid, "pin, input or readiness mismatch")
        if 0 < i < 5:
            require(row["at"] - rows[i-1]["at"] >= 4.5, "retry too early")
    require(rows[4]["at"] - rows[0]["at"] < 120, "outside start window")


def command(root, unit, expected):
    return ["systemd-run", "--user", "--collect", "--unit=" + unit,
            "--property=Type=exec", "--property=WorkingDirectory=" + str(root),
            # Hold stop-post briefly so --collect cannot erase the main exit first.
            "--property=ExecStopPost=/usr/bin/sleep 3",
            *("--property=" + item for item in POLICY),
            sys.executable, "-IB", str(Path(__file__).resolve()), "--child",
            *(expected[k] for k in INPUTS)]


class Manager:
    def __init__(self, root):
        self.root = root
        self.unit = "synthetic-" + uuid.uuid4().hex + ".service"
        self.bus_address = None
        self.started = False
        self.forced_cleanup = False

    def call(self, args, *, stage, optional=False):
        env = dict(os.environ, LC_ALL="C")
        if self.bus_address:
            env["DBUS_SESSION_BUS_ADDRESS"] = self.bus_address
        try:
            result = subprocess.run(args, timeout=6, capture_output=True, text=True,
                                    env=env)
        except subprocess.TimeoutExpired:
            raise Unsupported(stage + ".timeout") from None
        except OSError:
            raise Unsupported(stage + ".unavailable") from None
        if result.returncode:
            error = Unsupported if optional else Failure
            cause = journal_reader.bus_error(stage, result.stderr) if args[0] == "busctl" else "nonzero"
            raise error(stage + "." + cause)
        return result.stdout

    def ctl(self, *args, stage):
        return self.call(["systemctl", "--user", *args], stage=stage, optional=True)

    def observe(self):
        return journal_reader.follow(self)

    def absent(self):
        return not self.ctl("list-units", "--all", "--plain", "--no-legend",
                            "--no-pager", self.unit, stage="list-units").strip() and not any(
            self.unit in line.split() for line in
            self.ctl("list-jobs", "--no-legend", "--no-pager", stage="list-jobs").splitlines())

    def preflight(self):
        self.bus_address = journal_reader.user_bus("preflight")
        self.ctl("show", "--property=Version", "--value", stage="version")
        require(self.absent(), "unit name already in use")

    def launch(self, expected):
        args = command(self.root, self.unit, expected)
        self.call(args, stage="relaunch" if self.started else "launch", optional=not self.started)
        self.started = True
        self.argv = args[args.index(sys.executable):]

    def attest(self, row):
        raw = self.ctl("show", self.unit, "-p", "MainPID", "-p", "InvocationID",
                       "-p", "ActiveState", stage="attest")
        state = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
        if not row["invocation"] or not state.get("InvocationID"):
            raise Unsupported("attest.missing-id")
        require(state.get("ActiveState") == "active" and
                state["InvocationID"] == row["invocation"] and
                state.get("MainPID") == str(row["pid"]), "manager identity mismatch")
        args = Path("/proc", str(row["pid"]), "cmdline").read_bytes().split(b"\0")
        require(args == [os.fsencode(s) for s in self.argv] + [b""], "effective flags changed")

    def exit_state(self):
        fields = ("InvocationID", "SubState", "ExecMainPID", "ExecMainCode",
                  "ExecMainStatus", "ExecMainExitTimestampMonotonic", "Result")
        raw = self.ctl("show", self.unit, "--property=" + ",".join(fields), stage="exit-state")
        return dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)

    def cleanup(self):
        if not self.absent():
            self.forced_cleanup = True
            self.ctl("stop", self.unit, stage="cleanup")
            require(self.absent(), "unit cleanup incomplete")


def read_rows(root):
    data = (root / "events").read_text()
    return [json.loads(line) for line in data.split("\n")[:-1]]


def wait_for(check, seconds, reason, error=Failure):
    end = time.monotonic() + seconds
    while True:
        if check():
            return
        if time.monotonic() >= end:
            raise error(reason)
        time.sleep(.25)


def no_children(rows):
    return all(not Path("/proc", str(r["pid"])).exists() for r in rows)


def recovered_exit(state, row):
    # A live process also has default status zero. Require a recorded exit.
    if state.get("InvocationID"):
        require(state["InvocationID"] == row["invocation"], "wrong recovery invocation")
    if state.get("ExecMainPID") not in (None, "", "0"):
        require(state["ExecMainPID"] == str(row["pid"]), "wrong recovery PID")
    if state.get("Result"):
        require(state["Result"] == "success", "recovery manager failure")
    if state.get("ExecMainStatus"):
        require(state["ExecMainStatus"] == "0", "nonzero recovery status")
    if state.get("ExecMainCode") not in (None, "", "0"):
        require(state["ExecMainCode"] == "1", "abnormal recovery exit")
    return (state.get("SubState") == "stop-post"
            and state.get("InvocationID") == row["invocation"]
            and state.get("ExecMainPID") == str(row["pid"])
            and state.get("ExecMainCode") == "1"  # Linux CLD_EXITED
            and state.get("ExecMainStatus") == "0"
            and state.get("Result") == "success"
            and bool(re.fullmatch("[1-9][0-9]*", state.get("ExecMainExitTimestampMonotonic", ""))))


def exercise(root, manager, wait=wait_for, pause=time.sleep, gone=no_children):
    expected = seed(root)
    original = stores(root)
    (root / "events").touch()
    manager.preflight()
    try:
        with manager.observe() as reader:
            manager.launch(expected)

            def starts(n):
                reader.pump()
                return len(read_rows(root)) >= n

            wait(lambda: starts(1), 12, "initial start missing")
            first, = read_rows(root)
            require(first["ready"], "initial admission failed")
            manager.attest(first)
            (root / "policy").write_bytes(INVALID)
            wait(lambda: starts(5), 65, "four refused retries missing")
            initial = read_rows(root)
            validate(initial, expected)
            require(initial[0] == first, "attested invocation changed")
            try:
                wait(lambda: reader.evidence(initial), 18, "limit observation timeout", TimeoutError)
            except TimeoutError:
                raise Unsupported(reader.reason) from None
        manager.evidence = reader.proof
        journal_reader.verify(manager.evidence, initial)
        wait(manager.absent, 12, "failed unit or job still loaded")
        pause(6)
        rows = read_rows(root)
        validate(rows, expected)
        require(rows == initial, "initial records changed")
        require(manager.absent() and gone(rows), "unit, job or process survived")
        require(stores(root) == original, "store changed during exhaustion")
        (root / "policy").write_bytes(VALID)
        require(checks(root) == expected, "restore inputs differ")
        reader.check_identity(manager, "pre-relaunch")
        manager.launch(expected)
        wait(lambda: len(read_rows(root)) >= 6, 12, "explicit recovery missing")
        rows = read_rows(root)
        validate(rows, expected, recovered=True)
        require(rows[:5] == initial, "initial records changed")
        journal_reader.verify(manager.evidence, rows)
        manager.attest(rows[-1])
        (root / "finish").touch()
        proof = {}

        def observed_exit():
            state = manager.exit_state()
            if not recovered_exit(state, rows[-1]):
                return False
            proof.update(state)
            return True

        wait(observed_exit, 8, "missing recovery exit evidence", Unsupported)
        wait(manager.absent, 12, "recovered unit still present")
        require(gone(rows) and read_rows(root) == rows and stores(root) == original,
                "unexpected final process, retry or store change")
        reader.check_identity(manager, "post-recovery")
        if "warnings" in manager.evidence:
            journal_reader.verify(manager.evidence, rows)
            require(len(manager.evidence["binding"]["samples"]) == 5, "inconsistent manager evidence")
        rows[-1]["manager_exit"] = proof
        return rows
    finally:
        try:
            manager.cleanup()
        except Exception as exc:
            raise Failure("cleanup could not be verified") from exc


def deadline(*_):
    raise Failure("rehearsal deadline reached")


def main(args):
    manager = None

    def result(status, reason):
        print(json.dumps(dict(status=status, reason=public_reason(status, reason),
                              forced_cleanup=bool(manager and manager.forced_cleanup))))

    try:
        if args != ["--disposable-hosted-runner"]:
            raise Unsupported("runner.mode")
        if sys.platform != "linux":
            raise Unsupported("runner.platform")
        if os.geteuid() == 0:
            raise Unsupported("runner.root")
        if os.getenv("GITHUB_ACTIONS") != "true":
            raise Unsupported("runner.actions")
        if os.getenv("RUNNER_ENVIRONMENT") != "github-hosted":
            raise Unsupported("runner.hosted")
        for tool in UTILITIES:
            if not shutil.which(tool):
                raise Unsupported("missing." + tool)
        with tempfile.TemporaryDirectory() as d:
            signal.signal(signal.SIGALRM, deadline)
            signal.alarm(145)
            try:
                manager = Manager(Path(d))
                rows = exercise(Path(d), manager)
            finally:
                signal.alarm(0)
        require(not manager.forced_cleanup, "forced cleanup after recovery")
        print(json.dumps(dict(status="pass", base=BASE,
                              limit="manager-warning" if "warnings" in manager.evidence else "start-limit-hit",
                              collected=True, invocations=rows, journal=manager.evidence)))
        return 0
    except Unsupported as exc:
        result("unsupported", str(exc))
        return 77
    except Exception as exc:
        reason = str(exc) if isinstance(exc, Failure) else type(exc).__name__
        result("fail", reason)
        return 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        sys.exit(child(sys.argv[2:]))
    sys.exit(main(sys.argv[1:]))
