"""Bounded user-manager observation for the disposable supervisor rehearsal."""
from contextlib import closing, contextmanager
from fractions import Fraction
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import time
import uuid
import warning_model as model


class Unsupported(Exception):
    pass


class Failure(Exception):
    pass


def unique(pairs):
    data = dict(pairs)
    if len(pairs) != len(data):
        raise ValueError
    return data


def fingerprint(value):
    return sha256(value.encode()).hexdigest()


PHASES = ("preflight", "post-drain", "pre-relaunch", "post-recovery")
QUERIES = ("broker", "owner", "uid", "pid", "owner-recheck")
FIELDS = ("owner", "uid", "pid", "boot", "broker")
BUS_REASONS = {
    *(f"{phase}.{query}.{cause}" for phase in PHASES for query in QUERIES
      for cause in ("unavailable", "timeout", "transport", "denied", "nonzero", "invalid")),
    *(f"{phase}.{query}.no-owner" for phase in PHASES for query in ("owner", "owner-recheck")),
    *(f"{phase}.{cause}" for phase in PHASES
      for cause in ("runtime.missing", "runtime.invalid", "bus.missing", "bus.invalid",
                    "owner-recheck.changed", "uid.mismatch", "main-pid.mismatch", "boot.invalid")),
    *(f"{phase}.{field}.changed" for phase in PHASES[1:] for field in FIELDS),
}


def user_bus(phase):
    uid = os.getuid()
    runtime = Path("/run/user") / str(uid)
    if not os.environ.get("XDG_RUNTIME_DIR"):
        raise Unsupported(phase + ".runtime.missing")
    if os.environ["XDG_RUNTIME_DIR"] != str(runtime):
        raise Unsupported(phase + ".runtime.invalid")
    socket = runtime / "bus"
    for label, path in (("runtime", runtime), ("bus", socket)):
        try:
            info = path.lstat()
        except FileNotFoundError:
            raise Unsupported(f"{phase}.{label}.missing") from None
        except OSError:
            raise Unsupported(f"{phase}.{label}.invalid") from None
        valid = (stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700
                 if label == "runtime" else stat.S_ISSOCK(info.st_mode))
        if not valid or info.st_uid != uid:
            raise Unsupported(f"{phase}.{label}.invalid")
    return "unix:path=" + str(socket)


def bus_error(stage, diagnostic):
    # Only classify explicit, known C-locale diagnostics. Silence proves nothing.
    text = diagnostic.strip()
    if text in ("Call failed: Access denied", "Call failed: Permission denied",
                "Failed to connect to bus: Permission denied"):
        return "denied"
    if text.startswith("Failed to connect to bus: "):
        return "transport"
    if stage.endswith((".owner", ".owner-recheck")) and text in (
        "Call failed: org.freedesktop.DBus.Error.NameHasNoOwner",
        "Call failed: Could not get owner of name 'org.freedesktop.systemd1': no such name",
    ):
        return "no-owner"
    return "nonzero"


def manager_identity(call, phase):
    address = user_bus(phase)

    def query(label, method, pattern, *args):
        stage = phase + "." + label
        raw = call(["busctl", "--address=" + address, "call", "org.freedesktop.DBus",
                    "/org/freedesktop/DBus", "org.freedesktop.DBus", method, *args],
                   stage=stage, optional=True)
        match = re.fullmatch(pattern, raw.strip())
        if not match:
            raise Unsupported(stage + ".invalid")
        return match[1]

    def owner(label):
        return query(label, "GetNameOwner", r's "(:[0-9]+\.[0-9]+)"', "s", "org.freedesktop.systemd1")

    broker = query("broker", "GetId", r's "([0-9a-f]{32})"')
    name = owner("owner")
    uid = query("uid", "GetConnectionUnixUser", r"u ([0-9]+)", "s", name)
    if uid != str(os.getuid()):
        raise Unsupported(phase + ".uid.mismatch")
    pid = query("pid", "GetConnectionUnixProcessID", r"u ([1-9][0-9]*)", "s", name)
    if owner("owner-recheck") != name:
        raise Unsupported(phase + ".owner-recheck.changed")
    # A system manager record is corroboration only, never a fallback for the bus.
    try:
        main_pid = call(["systemctl", "--system", "show", "user@" + uid + ".service",
                         "--property=MainPID", "--value"], stage="main-pid", optional=True)
    except Unsupported as exc:
        if str(exc) not in ("main-pid.nonzero", "main-pid.timeout", "main-pid.unavailable"):
            raise
    else:
        if main_pid.strip() != pid:
            raise Unsupported(phase + ".main-pid.mismatch")
    try:
        boot = uuid.UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip()).hex
    except (OSError, ValueError):
        raise Unsupported(phase + ".boot.invalid") from None
    return name, uid, pid, boot, broker


def verify(proof, rows):
    """Check sanitized observations before accepting the denial."""
    def need(ok):
        if not ok:
            raise Failure("inconsistent manager evidence")

    if isinstance(proof, dict) and "warnings" in proof:
        need(model.REVIEW is not None and proof.keys() == {"scope", "control", "warnings", "binding", "exits"})
        manifest, pin, _ = model.REVIEW
        binding = proof["binding"]
        need(isinstance(binding, dict) and binding.keys() == {"manifest", "variant", "scope", "source", "samples"})
        need(binding["manifest"] == pin == model.digest(model.canonical(manifest))
             and binding["source"] == manifest["source"] and binding["variant"] == manifest["variant"]
             and binding["scope"] == proof["scope"])
        samples = binding["samples"]
        need(isinstance(samples, list) and len(samples) in ((4, 5) if len(rows) == 6 else (2, 3)))
        for phase, item in zip(model.PHASES, samples):
            need(isinstance(item, dict) and item == dict(phase=phase, anchor=samples[0].get("anchor"),
                                                       objects=manifest["objects"]))
            need(isinstance(item["anchor"], str) and re.fullmatch("[0-9a-f]{64}", item["anchor"]))
        need(isinstance(proof["warnings"], list) and len(proof["warnings"]) == 1)
        proof = dict(scope=proof["scope"], control=proof["control"], limit=proof["warnings"][0], exits=proof["exits"])
        expected = "manager-warning"
    else:
        need(isinstance(proof, dict) and proof.keys() == {"scope", "control", "limit", "exits"})
        expected = "start-limit-hit"
    exits = proof["exits"]
    need(isinstance(exits, list) and len(exits) <= 4)
    scope = proof["scope"]
    need(isinstance(scope, str) and re.fullmatch("[0-9a-f]{64}", scope))
    for key, index, result in (("control", 0, "exit-code"), ("limit", 4, expected)):
        event = proof[key]
        need(isinstance(event, dict) and event.keys() == {"scope", "invocation", "result", "us", "cursor"})
        need(event["scope"] == scope and event["invocation"] == rows[index]["invocation"]
             and event["result"] == result and type(event["us"]) is int and event["us"] > 0)
        need(isinstance(event["cursor"], str) and re.fullmatch("[0-9a-f]{64}", event["cursor"]))
    first, last = proof["control"], proof["limit"]
    need(first["cursor"] != last["cursor"] and first["us"] < last["us"])
    # Journal timestamps identify buckets. A shared bucket supplies no order.
    starts = [int(Fraction(str(row["at"])) * 10**6) for row in rows[:5]]
    need(starts[0] < first["us"] < starts[1] and starts[4] < last["us"])
    cursors = {first["cursor"], last["cursor"]}
    indices = {row["invocation"]: i for i, row in enumerate(rows[:5])}
    previous = 0
    for event in exits:
        need(isinstance(event, dict) and event.keys() == first.keys())
        need(event["scope"] == scope and event["result"] == "exit-code"
             and isinstance(event["invocation"], str))
        index = indices.get(event["invocation"], -1)
        need(index > previous and type(event["us"]) is int)
        end = starts[index + 1] if index < 4 else last["us"]
        need(starts[index] < event["us"] < end)
        cursor = event["cursor"]
        need(isinstance(cursor, str) and re.fullmatch("[0-9a-f]{64}", cursor) and cursor not in cursors)
        cursors.add(cursor)
        previous = index
    if len(rows) == 6:
        need(last["us"] + 6_000_000 <= Fraction(str(rows[5]["at"])) * 10**6)


class Reader:
    def __init__(self, unit, identity):
        self.unit = unit
        self.identity = identity
        owner, uid, pid, boot, broker = identity
        self.filters = dict(_BOOT_ID=boot, _UID=uid, _PID=pid, _COMM="systemd", USER_UNIT=unit)
        self.scope = fingerprint(json.dumps([broker, owner, self.filters], sort_keys=True))
        self.review = None
        if model.REVIEW is not None:
            self.sample("preflight")
        self.seen = set()
        self.events = []
        self.buffer = b""
        self.total = 0
        self.last = time.monotonic_ns() // 1000

    def sample(self, phase):
        try:
            if phase == "preflight":
                self.review = model.Observation(self.identity, self.scope, self.unit)
            else:
                self.review.observe(phase)
        except (OSError, LookupError, TypeError, ValueError, AttributeError):
            raise Unsupported("manager identity unverified") from None

    def check_identity(self, manager, phase):
        # Compare each snapshot to the original, even after the pipes close.
        current = manager_identity(manager.call, phase)
        for label, before, after in zip(FIELDS, self.identity, current, strict=True):
            if before != after:
                raise Unsupported(f"{phase}.{label}.changed")

        if self.review and len(self.review.binding["samples"]) > 1:
            self.sample(phase)

    def ingest(self, line):
        try:
            event = json.loads(line, object_pairs_hook=unique)
            if not isinstance(event, dict) or any(event.get(k) != v for k, v in self.filters.items()):
                raise ValueError
            cursor = event["__CURSOR"]
            raw = event["__MONOTONIC_TIMESTAMP"]
            if not isinstance(cursor, str) or not cursor or not re.fullmatch("[0-9]+", raw):
                raise ValueError
            us = int(raw)
            marker = fingerprint(cursor)
            if marker in self.seen or not self.last <= us <= time.monotonic_ns() // 1000:
                raise ValueError
            self.seen.add(marker)
            self.last = us
        except (ValueError, KeyError, TypeError, RecursionError):
            raise Unsupported("journal discontinuous") from None
        # This stream ends before recovery. Only refusal exits and a literal
        # denial are valid results, including bytes read during final drain.
        present = "UNIT_RESULT" in event
        result = event.get("UNIT_RESULT")
        if present and (type(result) is not str or result not in ("exit-code", "start-limit-hit")):
            raise Failure("inconsistent manager evidence")
        if (event.get("CODE_FUNC") == "unit_test_start_limit"
                and event.get("MESSAGE") in ("Start request repeated too quickly.",
                                             self.unit + ": Start request repeated too quickly.")):
            if present:
                raise Failure("inconsistent manager evidence")
            if self.review:
                if event["CODE_FUNC"] != self.review.function or event["MESSAGE"] != self.review.message:
                    raise Failure("inconsistent manager evidence")
                if any(e["result"] == "manager-warning" for e in self.events):
                    raise Failure("duplicate manager denial")
                self.sample("capture")
                result = "manager-warning"
            else:
                result = "warning"
        elif self.review and (event.get("CODE_FUNC") == self.review.function
                              or event.get("MESSAGE") == self.review.message):
            raise Failure("inconsistent manager evidence")
        elif not present:
            return
        invocation = event.get("USER_INVOCATION_ID")
        if not isinstance(invocation, str) or not re.fullmatch("[0-9a-f]{32}", invocation):
            raise Unsupported("journal invocation unverified")
        self.events.append(dict(scope=self.scope, invocation=invocation, result=result, us=us, cursor=marker))

    @staticmethod
    def check_diagnostic(diagnostic):
        if diagnostic:
            if any(text in diagnostic.lower() for text in (b"permission denied", b"access denied",
                                                             b"insufficient permissions")):
                raise Unsupported("journal denied")
            if b"No journal files were found" in diagnostic:
                raise Unsupported("journal visibility unproven")
            raise Unsupported("journal discontinuous")

    def consume(self, block):
        *lines, self.buffer = (self.buffer + block).split(b"\n")
        for line in lines:
            self.ingest(line)

    def pump(self):
        proc = self.process
        diagnostic = proc.stderr.read(8192)
        if diagnostic == b"":
            raise Unsupported("journal discontinuous")
        self.check_diagnostic(diagnostic)
        if proc.poll() is not None:
            raise Unsupported("journal discontinuous")
        while True:
            block = proc.stdout.read(8192)
            if block is None:
                return
            self.total += len(block)
            if not block or self.total > 262144:
                raise Unsupported("journal discontinuous")
            self.consume(block)

    def drain(self, deadline):
        # Keep both nonblocking pipes open until EOF. Classify only after
        # collecting the tail, including diagnostics split across reads.
        output, errors = bytearray(), bytearray()
        pending = [(self.process.stdout, output), (self.process.stderr, errors)]
        while pending:
            progress = False
            for stream, data in pending.copy():
                if time.monotonic() >= deadline:
                    raise Unsupported("journal discontinuous")
                block = stream.read(min(8192, 262145 - self.total))
                if block is None:
                    continue
                progress = True
                if not block:
                    pending.remove((stream, data))
                    continue
                self.total += len(block)
                if self.total > 262144:
                    raise Unsupported("journal discontinuous")
                data.extend(block)
            if not progress:
                time.sleep(0.01)
        self.check_diagnostic(errors)
        self.consume(bytes(output))
        if self.buffer:
            raise Unsupported("journal discontinuous")

    def evidence(self, rows):
        self.pump()
        return self.validate_events(rows)

    def validate_events(self, rows):
        control = limit = None
        warning = False
        for event in self.events:
            if event["result"] == "exit-code":
                if limit:
                    raise Failure("inconsistent manager evidence")
                if event["invocation"] == rows[0]["invocation"]:
                    if control:
                        raise Failure("duplicate control")
                    control = event
                continue
            if event["invocation"] != rows[4]["invocation"] or event["us"] < int(Fraction(str(rows[4]["at"])) * 10**6):
                raise Failure("unrelated or early manager denial")
            if event["result"] == "warning":
                warning = True
            elif limit:
                raise Failure("duplicate manager denial")
            else:
                limit = event
        if control and not (int(Fraction(str(rows[0]["at"])) * 10**6) <= control["us"]
                            < Fraction(str(rows[1]["at"])) * 10**6):
            raise Failure("inconsistent manager evidence")
        if not control:
            self.reason = "journal visibility unproven"
        elif not limit:
            self.reason = "journal warning only" if warning else "journal event missing"
        else:
            exits = [e for e in self.events if e["result"] == "exit-code" and e is not control]
            if limit["result"] == "manager-warning":
                proof = dict(scope=self.scope, control=control, warnings=[limit],
                             binding=self.review.binding, exits=exits)
            else:
                proof = dict(scope=self.scope, control=control, limit=limit, exits=exits)
            verify(proof, rows)
            self.rows = rows
            self.proof = proof
            return proof
        return None


def stop(proc):
    # A pre-existing exit cannot prove continuous observation. Always wait,
    # even if signaling fails or the rehearsal deadline interrupts cleanup.
    try:
        running = proc.poll() is None
        if running:
            proc.terminate()
        status = proc.wait(timeout=2)
    except (OSError, subprocess.TimeoutExpired, Failure) as exc:
        try:
            proc.kill()
        except (OSError, Failure):
            pass
        try:
            proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired, Failure) as reap_error:
            raise Failure("journal reader cleanup unverified") from reap_error
        raise Failure("journal reader forced cleanup") from exc
    return running and status == -signal.SIGTERM


@contextmanager
def follow(manager):
    reader = Reader(manager.unit, manager_identity(manager.call, "preflight"))
    args = ["journalctl", "--user", "--follow", "--no-tail", "--no-pager", "--output=json",
            "--since=@" + str(int(time.time())), "--output-fields=" +
            ",".join([*reader.filters, "UNIT_RESULT", "USER_INVOCATION_ID", "CODE_FUNC", "MESSAGE"]),
            *(f"{k}={v}" for k, v in reader.filters.items())]
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
                                env=dict(os.environ, LC_ALL="C"))
    except OSError:
        raise Unsupported("journal reader unavailable") from None
    with closing(proc.stdout), closing(proc.stderr):
        reader.process = proc
        try:
            for stream in (proc.stdout, proc.stderr):
                os.set_blocking(stream.fileno(), False)
            reader.pump()
            try:
                yield reader
            except Unsupported as exc:
                if str(exc) not in ("journal event missing", "journal warning only", "journal visibility unproven"):
                    raise
                missing = exc
            else:
                missing = None
            reader.pump()
        finally:
            expected_stop = stop(proc)
        # The writer is reaped. A blocked writer that needed a kill already
        # failed above. Never accept would-block as EOF on either pipe.
        reader.drain(time.monotonic() + 2)
        if not expected_stop:
            raise Unsupported("journal discontinuous")
        reader.check_identity(manager, "post-drain")
        if missing:
            raise missing
        if not reader.validate_events(reader.rows):
            raise Unsupported("journal discontinuous")
