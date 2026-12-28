"""Bounded user-manager observation for the disposable supervisor rehearsal."""
from contextlib import closing, contextmanager
from fractions import Fraction
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time
import uuid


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


def manager_identity(call):
    def query(method, name, kind):
        result = call(["busctl", "--user", "call", "org.freedesktop.DBus", "/org/freedesktop/DBus",
                       "org.freedesktop.DBus", method, "s", name], stage="bus-identity", optional=True)
        prefix, _, value = result.strip().partition(" ")
        if prefix != kind:
            raise Unsupported("manager identity unverified")
        return value

    def owner():
        name = query("GetNameOwner", "org.freedesktop.systemd1", "s")
        if not re.fullmatch(r'":[0-9]+\.[0-9]+"', name):
            raise Unsupported("manager owner unverified")
        return name[1:-1]

    name = owner()
    uid = query("GetConnectionUnixUser", name, "u")
    pid = query("GetConnectionUnixProcessID", name, "u")
    if uid != str(os.getuid()) or not re.fullmatch("[1-9][0-9]*", pid) or owner() != name:
        raise Unsupported("manager identity unverified")
    try:
        boot = uuid.UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip()).hex
    except (OSError, ValueError):
        raise Unsupported("boot identity unverified") from None
    return name, uid, pid, boot


def verify(proof, rows):
    """Check the same sanitized proof at collection and at the workflow boundary."""
    def need(ok):
        if not ok:
            raise Failure("inconsistent manager evidence")

    need(isinstance(proof, dict) and proof.keys() == {"scope", "control", "limit"})
    scope = proof["scope"]
    need(isinstance(scope, str) and re.fullmatch("[0-9a-f]{64}", scope))
    for key, index, result in (("control", 0, "exit-code"), ("limit", 4, "start-limit-hit")):
        event = proof[key]
        need(isinstance(event, dict) and event.keys() == {"scope", "invocation", "result", "us", "cursor"})
        need(event["scope"] == scope and event["invocation"] == rows[index]["invocation"]
             and event["result"] == result and type(event["us"]) is int and event["us"] > 0)
        need(isinstance(event["cursor"], str) and re.fullmatch("[0-9a-f]{64}", event["cursor"]))
        need(event["us"] >= int(Fraction(str(rows[index]["at"])) * 10**6))
    first, last = proof["control"], proof["limit"]
    need(first["cursor"] != last["cursor"] and first["us"] < last["us"])
    need(first["us"] < Fraction(str(rows[1]["at"])) * 10**6)
    if len(rows) == 6:
        need(last["us"] + 6_000_000 <= Fraction(str(rows[5]["at"])) * 10**6)


class Reader:
    def __init__(self, unit, identity):
        self.unit = unit
        self.identity = identity
        owner, uid, pid, boot = identity
        self.filters = dict(_BOOT_ID=boot, _UID=uid, _PID=pid, _COMM="systemd", USER_UNIT=unit)
        self.scope = fingerprint(json.dumps([owner, self.filters], sort_keys=True))
        self.seen = set()
        self.events = []
        self.buffer = b""
        self.total = 0
        self.last = time.monotonic_ns() // 1000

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
        result = event.get("UNIT_RESULT")
        if (event.get("CODE_FUNC") == "unit_test_start_limit"
                and event.get("MESSAGE") in ("Start request repeated too quickly.",
                                             self.unit + ": Start request repeated too quickly.")):
            result = "warning"
        elif result not in ("exit-code", "start-limit-hit"):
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
            proof = dict(scope=self.scope, control=control, limit=limit)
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
    reader = Reader(manager.unit, manager_identity(manager.call))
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
        if not expected_stop or manager_identity(manager.call) != reader.identity:
            raise Unsupported("journal discontinuous")
        if missing:
            raise missing
        if not reader.validate_events(reader.rows):
            raise Unsupported("journal discontinuous")
