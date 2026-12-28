"""Synthetic streams only. Never query a journal, bus or running unit."""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import journal_reader as j
import report_check
import supervisor as s
from test_report_check import wrapper_rows
from test_supervisor import Fixture, proof


IDENTITY = (":1.12", "1000", "42", "a"*32, "b"*32)


def record(n, result="exit-code", **changes):
    raw = dict(_COMM="systemd", _BOOT_ID="a"*32, _UID="1000", _PID="42", USER_UNIT=Fixture.unit,
               USER_INVOCATION_ID=f"{n:032x}", UNIT_RESULT=result, __CURSOR=f"secret-cursor-{n}",
               __MONOTONIC_TIMESTAMP=str(n*5000000+100000), MESSAGE="private fixture text")
    return (json.dumps({**raw, **changes})+"\n").encode()


def without_result(line):
    event = json.loads(line)
    del event["UNIT_RESULT"]
    return (json.dumps(event) + "\n").encode()


FIRST = record(1)
LAST = record(5, "start-limit-hit")
WARNING = record(5, "exit-code", CODE_FUNC="unit_test_start_limit",
                 MESSAGE="fixture.service: Start request repeated too quickly.")


BUS_REPLIES = ['s "' + "b"*32 + '"', 's ":1.12"', "u 1000", "u 42", 's ":1.12"']
read_text = Path.read_text


def fixture_boot(path, *args, **kwargs):
    return "a"*32 if path.name == "boot_id" else read_text(path, *args, **kwargs)


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("subprocess.run", side_effect=AssertionError("offline only")))
        self.enterContext(patch.object(j.time, "monotonic_ns", side_effect=[4000000000]+[60000000000]*100))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(folder)
        self.manager = Fixture(self.root)
        self.manager.expected = s.seed(self.root)
        self.manager.call = Mock(side_effect=AssertionError)
        self.manager.observe = lambda: j.follow(self.manager)
        self.identity = self.enterContext(patch.object(j, "manager_identity", return_value=IDENTITY))
        self.enterContext(patch.object(j.os, "set_blocking"))
        self.process = Mock()
        self.process.poll.return_value = None
        self.process.wait.return_value = -15
        self.tail = [b""]
        self.diagnostics = [b""]
        self.manager.forced_cleanup = False
        self.process.stderr.read.return_value = None
        self.process.stdout.read.return_value = None
        self.spawn = self.enterContext(patch.object(j.subprocess, "Popen", return_value=self.process))

    def run_case(self, data=FIRST+LAST, exercise=s.exercise, pause=lambda _: None):
        # Start the reader before manager.launch. Deliver bytes after the fifth row.
        live = iter([None, None, None, data, None, None])

        def stdout(size):
            if self.process.wait.called:
                return self.tail.pop(0)
            if self.process.stdout.read.call_count == 6 and getattr(self, "late_denial", False):
                self.diagnostics[:0] = [b"Permission ", b"denied private fixture"]
            return next(live)

        def stderr(size):
            if self.process.wait.called:
                return self.diagnostics.pop(0)
            return self.process.stderr.read.return_value

        self.process.stdout.read.side_effect = stdout
        self.process.stderr.read.side_effect = stderr
        try:
            return exercise(self.root, self.manager, self.manager.wait, pause, lambda _: True)
        finally:
            if self.process.poll.return_value is None:
                self.process.terminate.assert_called_once()
            self.process.wait.assert_called()
            self.process.stdout.close.assert_called_once()
            self.process.stderr.close.assert_called_once()
            self.assertTrue(self.manager.cleaned)

    def shutdown_case(self, code, reason=None, *, launches=None, pause=lambda _: None):
        # Use the actual probe serializer and the hosted step validator.
        def replay(root, manager):
            return self.run_case(pause=pause)

        with (patch.object(s.sys, "platform", "linux"), patch.object(s.os, "geteuid", return_value=1000),
              patch.dict(s.os.environ, GITHUB_ACTIONS="true", RUNNER_ENVIRONMENT="github-hosted"),
              patch.object(s.shutil, "which", return_value="fixture"), patch.object(s.signal, "alarm"),
              patch.object(s.signal, "signal"), patch.object(s, "Manager", return_value=self.manager),
              patch.object(s, "exercise", replay), redirect_stdout(io.StringIO()) as out):
            actual = s.main(["--disposable-hosted-runner"])
        raw = out.getvalue()
        self.assertEqual(actual, code, raw)
        checked = report_check.check(raw, actual, start_ns=4000000000, end_ns=56000000000)
        self.assertEqual(checked.get("reason"), reason)
        self.assertEqual(len(self.manager.commands), launches or (1 if code else 2))
        self.assertNotIn("private fixture", raw)
        return actual, raw

    def test_shutdown_success(self):
        self.tail = [None, without_result(record(5, __CURSOR="extra")), b""]
        self.diagnostics = [None, b""]
        self.shutdown_case(0)
        self.assertFalse(self.tail or self.diagnostics)

    def test_shutdown_exit(self):
        self.process.wait.return_value = 1
        self.shutdown_case(77, "journal discontinuous")

    def test_shutdown_clean_but_unexpected_exit(self):
        self.process.wait.return_value = 0
        self.shutdown_case(77, "journal discontinuous")

    def test_shutdown_signal_failure(self):
        self.process.terminate.side_effect = OSError
        self.process.wait.return_value = -9
        self.shutdown_case(1, "journal reader forced cleanup")
        self.process.kill.assert_called_once()

    def test_shutdown_late_denial(self):
        self.late_denial = True
        self.shutdown_case(77, "journal denied")

    def test_shutdown_partial(self):
        self.tail.insert(0, b"{")
        self.shutdown_case(77, "journal discontinuous")

    def test_shutdown_duplicate(self):
        self.tail.insert(0, LAST)
        self.shutdown_case(77, "journal discontinuous")

    def test_shutdown_distinct_duplicate(self):
        self.tail.insert(0, record(5, "start-limit-hit", __CURSOR="second"))
        self.shutdown_case(1, "duplicate manager denial")

    def test_shutdown_overflow(self):
        self.tail = [b"x"*8192]*32
        self.shutdown_case(77, "journal discontinuous")

    def test_shutdown_timeout(self):
        self.diagnostics = [None]

        def finish(timeout):
            self.enterContext(patch.object(j.time, "monotonic", side_effect=[0, 0, 0, 3]))
            return -15

        self.process.wait.side_effect = finish
        self.shutdown_case(77, "journal discontinuous")

    def test_shutdown_forced(self):
        self.process.wait.side_effect = [subprocess.TimeoutExpired("fixture", 2), -9]
        self.shutdown_case(1, "journal reader forced cleanup")
        self.process.kill.assert_called_once()
        self.assertEqual(self.process.wait.call_count, 2)

    def test_shutdown_reap_failure(self):
        self.process.wait.side_effect = subprocess.TimeoutExpired("fixture", 2)
        self.shutdown_case(1, "journal reader cleanup unverified")
        self.process.kill.assert_called_once()
        self.assertEqual(self.process.wait.call_count, 2)

    def test_positive_and_scoped(self):
        original = self.manager.launch

        def launch(expected):
            self.spawn.assert_called_once()
            original(expected)

        self.manager.launch = launch
        self.run_case()
        args = self.spawn.call_args.args[0]
        for arg in ("--follow", "--user", "_UID=1000", "_PID=42", "_COMM=systemd",
                    "_BOOT_ID="+"a"*32, "USER_UNIT=fixture.service"):
            self.assertIn(arg, args)
        self.assertNotIn("-q", args)
        self.assertTrue(any(a.startswith("--since=") for a in args))
        exported = json.dumps(self.manager.evidence)
        for literal in ("secret-cursor", "private fixture", "MESSAGE", "fixture.service"):
            self.assertNotIn(literal, exported)

    def test_denied(self):
        self.process.stderr.read.return_value = b"Permission denied private fixture"
        with self.assertRaisesRegex(j.Unsupported, "^journal denied$"):
            self.run_case()
        self.assertFalse(self.manager.commands)

    def test_unproven(self):
        with self.assertRaisesRegex(j.Unsupported, "visibility unproven"):
            self.run_case(None)

    def test_limit_without_control(self):
        with self.assertRaisesRegex(j.Unsupported, "visibility unproven"):
            self.run_case(LAST)

    def test_missing(self):
        with self.assertRaisesRegex(j.Unsupported, "event missing"):
            self.run_case(FIRST)

    def test_warning_only(self):
        with self.assertRaisesRegex(j.Unsupported, "warning only"):
            self.run_case(FIRST+without_result(WARNING))

    def test_mixed_warning_only(self):
        with self.assertRaisesRegex(j.Failure, "inconsistent manager evidence"):
            self.run_case(FIRST+WARNING)

    def test_text_is_not_denial(self):
        with self.assertRaisesRegex(j.Unsupported, "event missing"):
            self.run_case(FIRST+record(5, MESSAGE="Failed with result 'start-limit-hit'."))

    def test_duplicate_cursor(self):
        with self.assertRaisesRegex(j.Unsupported, "discontinuous"):
            self.run_case(FIRST+FIRST+LAST)

    def test_partial_stream(self):
        with self.assertRaisesRegex(j.Unsupported, "discontinuous"):
            self.run_case(FIRST+LAST+b"{")

    def test_exit(self):
        self.process.poll.return_value = 0
        with self.assertRaisesRegex(j.Unsupported, "discontinuous"):
            self.run_case()

    def test_manager_replaced(self):
        self.identity.side_effect = [IDENTITY, (":1.99", *IDENTITY[1:])]
        self.shutdown_case(77, "post-drain.owner.changed")

    def test_bus_failure_before_reader(self):
        self.identity.side_effect = j.Unsupported("preflight.owner.no-owner")
        with self.assertRaisesRegex(j.Unsupported, "preflight.owner.no-owner"):
            s.exercise(self.root, self.manager, self.manager.wait, lambda _: None, lambda _: True)
        self.spawn.assert_not_called()
        self.assertFalse(self.manager.commands)
        self.assertTrue(self.manager.cleaned)

    def test_bus_missing_after_drain(self):
        self.identity.side_effect = [IDENTITY, j.Unsupported("post-drain.bus.missing")]
        self.shutdown_case(77, "post-drain.bus.missing")
        self.assertFalse(self.tail or self.diagnostics)

    def test_broker_replaced(self):
        self.identity.side_effect = [IDENTITY, (*IDENTITY[:-1], "c"*32)]
        self.shutdown_case(77, "post-drain.broker.changed")

    def test_pid_replaced(self):
        self.identity.side_effect = [IDENTITY, (*IDENTITY[:2], "43", *IDENTITY[3:])]
        self.shutdown_case(77, "post-drain.pid.changed")

    def test_boot_replaced(self):
        self.identity.side_effect = [IDENTITY, (*IDENTITY[:3], "c"*32, IDENTITY[-1])]
        self.shutdown_case(77, "post-drain.boot.changed")

    def test_uid_replaced(self):
        self.identity.side_effect = [IDENTITY, (IDENTITY[0], "1001", *IDENTITY[2:])]
        self.shutdown_case(77, "post-drain.uid.changed")

    def test_wrong_invocation(self):
        with self.assertRaisesRegex(j.Failure, "unrelated"):
            self.run_case(FIRST+record(4, "start-limit-hit"))

    def test_early_denial(self):
        with self.assertRaisesRegex(j.Failure, "early"):
            self.run_case(FIRST+record(5, "start-limit-hit", __MONOTONIC_TIMESTAMP="24999999"))

    def test_late_control(self):
        with self.assertRaisesRegex(j.Failure, "inconsistent"):
            self.run_case(record(1, __MONOTONIC_TIMESTAMP="10000000")+LAST)

    def test_launch_failure(self):
        self.manager.launch = Mock(side_effect=j.Failure("launch failed"))
        with self.assertRaisesRegex(j.Failure, "launch failed"):
            self.run_case()

    def test_force_reap(self):
        self.process.wait.side_effect = [subprocess.TimeoutExpired("fixture", 2), -9]
        with self.assertRaisesRegex(j.Failure, "forced cleanup"):
            self.run_case()
        self.process.kill.assert_called_once()
        self.assertEqual(self.process.wait.call_count, 2)

    def test_cleanup_failure_overrides_unsupported(self):
        self.process.wait.side_effect = subprocess.TimeoutExpired("fixture", 2)
        with self.assertRaisesRegex(j.Failure, "reader cleanup"):
            self.run_case(None)

    def test_wrong_first_invocation(self):
        with self.assertRaisesRegex(j.Unsupported, "visibility unproven"):
            self.run_case(record(1, USER_INVOCATION_ID="b"*32)+LAST)

    def test_early_control(self):
        with self.assertRaisesRegex(j.Failure, "inconsistent"):
            self.run_case(record(1, __MONOTONIC_TIMESTAMP="4999999")+LAST)

    def test_duplicate_field(self):
        with self.assertRaisesRegex(j.Unsupported, "discontinuous"):
            self.run_case(FIRST + b'{"UNIT_RESULT":"warning",' + LAST[1:])

    def test_cleanup_records_forced_stop(self):
        manager = s.Manager(self.root)
        manager.absent = Mock(side_effect=[False, True])
        manager.ctl = Mock()
        manager.cleanup()
        manager.ctl.assert_called_once_with("stop", manager.unit, stage="cleanup")
        self.assertTrue(manager.forced_cleanup)

    def test_filters_and_capacity(self):
        reader = j.Reader(Fixture.unit, IDENTITY)
        for field in ("_UID", "_PID", "_BOOT_ID", "_COMM", "USER_UNIT", "__MONOTONIC_TIMESTAMP"):
            with self.subTest(field=field), self.assertRaises(j.Unsupported):
                reader.ingest(record(1, **{field:"other"}))
        with self.assertRaises(j.Unsupported):
            reader.ingest(record(1, __MONOTONIC_TIMESTAMP="1"))
        reader.process = self.process
        self.process.stdout.read.return_value = b"x"*8192
        with self.assertRaisesRegex(j.Unsupported, "discontinuous"):
            reader.pump()

    def test_quiet_interval_replaced(self):
        def switch(seconds):
            self.assertEqual(seconds, 6)
            self.assertEqual(self.identity.call_count, 2)
            self.identity.return_value = (":1.22", "1000", "77", IDENTITY[3], "c"*32)

        self.shutdown_case(77, "pre-relaunch.owner.changed", pause=switch)
        self.assertEqual(self.manager.attested, [1001])

    def test_recovery_replaced(self):
        exit_state = self.manager.exit_state

        def switch():
            self.assertEqual(self.identity.call_count, 3)
            self.identity.return_value = (*IDENTITY[:-1], "c"*32)
            return exit_state()

        self.manager.exit_state = switch
        self.shutdown_case(77, "post-recovery.broker.changed", launches=2)
        self.assertEqual(self.manager.attested, [1001, 1006])

    def test_shutdown_final_verification_failed(self):
        reason = "post-recovery.owner-recheck.timeout"
        self.identity.side_effect = [IDENTITY]*3 + [j.Unsupported(reason)]
        self.shutdown_case(77, reason, launches=2)

    def test_shutdown_cleanup_overrides_final_verification(self):
        self.identity.side_effect = [IDENTITY]*3 + [j.Unsupported("post-recovery.bus.missing")]

        def cleanup():
            self.manager.cleaned = True
            self.manager.forced_cleanup = True
            raise OSError("private fixture")

        self.manager.cleanup = cleanup
        _, raw = self.shutdown_case(1, "cleanup could not be verified", launches=2)
        self.assertTrue(json.loads(raw)["forced_cleanup"])

    def test_bus_identity(self):
        # Exercise the real parser at all four observation boundaries.
        def snapshot(call, phase):
            if phase == "post-drain":
                self.process.wait.assert_called_once()
                self.assertFalse(self.tail or self.diagnostics)
                self.assertEqual(len(self.manager.commands), 1)
            if phase == "pre-relaunch":
                self.assertEqual(self.manager.count, 5)
                self.assertEqual(s.checks(self.root), self.manager.expected)
            if phase == "post-recovery":
                self.assertEqual(self.manager.attested, [1001, 1006])
                self.assertTrue((self.root / "finish").exists())
            return self.identity_original(call, phase)

        self.identity.side_effect = snapshot
        self.manager.call.side_effect = [*BUS_REPLIES, "42"] * 4
        with (patch.object(j.os, "getuid", return_value=1000), patch.object(j, "user_bus", return_value="fixture"),
              patch.object(Path, "read_text", autospec=True, side_effect=fixture_boot)):
            self.shutdown_case(0)
        calls = self.manager.call.call_args_list
        self.assertEqual([item.args[1] for item in self.identity.call_args_list],
                         ["preflight", "post-drain", "pre-relaunch", "post-recovery"])
        for index, phase in enumerate(j.PHASES):
            offset = 6 * index
            queries = calls[offset:offset+5]
            self.assertEqual([item.kwargs["stage"] for item in queries],
                             [phase + "." + key for key in j.QUERIES])
            self.assertEqual([item.args[0][6] for item in queries],
                             ["GetId", "GetNameOwner", "GetConnectionUnixUser",
                              "GetConnectionUnixProcessID", "GetNameOwner"])
            self.assertEqual(len(queries[0].args[0]), 7)
            self.assertTrue(all(item.args[0][1] == "--address=fixture" for item in queries))
            self.assertEqual([item.args[0][-1] for item in queries[2:4]], [":1.12", ":1.12"])

    identity_original = staticmethod(j.manager_identity)


class WrapperJournalTests(unittest.TestCase):
    def test_diagnostic_redaction(self):
        for message in ("journal denied", "journal visibility unproven", "journal discontinuous",
                        "journal event missing", "journal warning only", "private fixture"):
            raw = json.dumps(dict(status="unsupported", reason=message, forced_cleanup=True))
            report = report_check.check(raw, 77)
            self.assertEqual(report["reason"], message if message.startswith("journal ") else "other probe unsupported")
            self.assertTrue(report["forced_cleanup"])

    def test_both_validators(self):
        rows = wrapper_rows()
        journal = proof(rows)
        for key, field, value in (("control", "invocation", rows[1]["invocation"]),
                                  ("control", "us", 4999999), ("control", "us", 13000000),
                                  ("limit", "invocation", rows[3]["invocation"]),
                                  ("limit", "result", "warning"), ("limit", "scope", "f"*64),
                                  ("limit", "us", 36999999), ("limit", "us", 50000000),
                                  ("limit", "cursor", journal["control"]["cursor"]),
                                  ("limit", "us", True), ("control", "MESSAGE", "raw")):
            bad = deepcopy(journal)
            bad[key][field] = value
            with self.subTest(key=key, field=field, value=value):
                with self.assertRaises(j.Failure):
                    j.verify(bad, rows)
                raw = json.dumps(dict(status="pass", base=s.BASE, limit="start-limit-hit",
                                      collected=True, invocations=rows, journal=bad))
                with self.assertRaises(ValueError):
                    report_check.check(raw, 0, start_ns=0, end_ns=56000000000)


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(s.sys, "platform", "linux"))
        self.enterContext(patch.object(s.os, "geteuid", return_value=1000))
        self.enterContext(patch.dict(s.os.environ, GITHUB_ACTIONS="true", RUNNER_ENVIRONMENT="github-hosted"))
        self.enterContext(patch.object(s.signal, "alarm"))
        self.enterContext(patch.object(s.signal, "signal"))
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError("offline only")))
        self.run_command = self.enterContext(patch.object(subprocess, "run", side_effect=AssertionError("offline only")))
        self.which = self.enterContext(patch.object(s.shutil, "which", return_value="fixture"))

    def check_case(self, reason, *, code=77, args=None, forced=False):
        with redirect_stdout(io.StringIO()) as output:
            actual = s.main(["--disposable-hosted-runner"] if args is None else args)
        self.assertEqual(actual, code)
        expected = dict(status="unsupported" if code == 77 else "fail", reason=reason, forced_cleanup=forced)
        raw = output.getvalue()
        self.assertEqual(json.loads(raw), expected)
        self.assertEqual(report_check.check(raw, code), expected)
        return actual, raw

    def test_runner_and_utility_guards(self):
        with patch.object(s, "exercise", side_effect=AssertionError("unexpected exercise")):
            self.check_case("runner.mode", args=["private fixture"])
            with patch.object(s.sys, "platform", "private fixture"):
                self.check_case("runner.platform")
            with patch.object(s.os, "geteuid", return_value=0):
                self.check_case("runner.root")
            for key, reason in (("GITHUB_ACTIONS", "runner.actions"), ("RUNNER_ENVIRONMENT", "runner.hosted")):
                with patch.dict(s.os.environ, {key: "private fixture"}):
                    self.check_case(reason)
            for missing in ("systemctl", "systemd-run", "journalctl", "busctl"):
                self.which.side_effect = lambda name: None if name == missing else "fixture"
                self.check_case("missing." + missing)
        self.run_command.assert_not_called()

    def test_command_categories(self):
        def relaunch(root, manager):
            manager.started = True
            manager.launch(s.seed(root))

        for stage, action in (
            ("version", lambda root, m: m.preflight()),
            ("list-units", lambda root, m: m.absent()),
            ("list-jobs", lambda root, m: m.absent()),
            ("preflight.broker", lambda root, m: j.manager_identity(m.call, "preflight")),
            ("launch", lambda root, m: m.launch(s.seed(root))),
            ("attest", lambda root, m: m.attest({"pid": 1, "invocation": "fixture"})),
            ("exit-state", lambda root, m: m.exit_state()),
            ("relaunch", relaunch),
        ):
            for cause in ("unavailable", "timeout", "nonzero"):
                def command(argv, **kwargs):
                    if stage == "list-jobs" and argv[2] == "list-units":
                        return subprocess.CompletedProcess([], 0, "")
                    if cause == "unavailable":
                        raise OSError("private fixture")
                    if cause == "timeout":
                        raise subprocess.TimeoutExpired("private fixture", 6)
                    return subprocess.CompletedProcess([], 1, "private fixture", "private fixture")

                self.run_command.side_effect = command
                with (self.subTest(stage=stage, cause=cause), patch.object(s, "exercise", action),
                      patch.object(j, "user_bus", return_value="fixture")):
                    code = 1 if (stage, cause) == ("relaunch", "nonzero") else 77
                    self.check_case(stage + "." + cause, code=code)

    def test_missing_evidence(self):
        def attest(root, manager):
            with patch.object(manager, "ctl", return_value=""):
                manager.attest({"pid": 1, "invocation": "fixture"})

        def rows(root, manager):
            s.validate([{"invocation": ""}] * 5, {})

        with patch.object(s, "exercise", attest):
            self.check_case("attest.missing-id")
        with patch.object(s, "exercise", rows):
            self.check_case("rows.missing-id")

    def test_cleanup_overrides_unsupported(self):
        with (patch.object(s.Manager, "preflight"), patch.object(s.Manager, "absent", return_value=False),
              patch.object(s.Manager, "observe", side_effect=j.Unsupported("preflight.broker.timeout"))):
            self.run_command.side_effect = OSError("private fixture")
            self.check_case("cleanup could not be verified", code=1, forced=True)

    def test_unknown_and_mismatched_categories(self):
        for code, error, wrong in ((77, j.Unsupported, "relaunch.nonzero"), (1, j.Failure, "launch.nonzero")):
            status = "unsupported" if code == 77 else "fail"
            for reason in (wrong, "version.missing-id", "runner.timeout", "missing.private",
                           "preflight.uid.no-owner", "post-drain.owner.denied private fixture",
                           "preflight.broker.changed", "bus-identity.nonzero",
                           "launch.timeout\nprivate fixture", "private fixture"):
                with self.subTest(reason=reason), patch.object(s, "exercise", side_effect=error(reason)):
                    self.check_case("other probe " + status, code=code)
                    raw = json.dumps(dict(status=status, reason=reason, forced_cleanup=False))
                    self.assertEqual(report_check.check(raw, code)["reason"], "other probe " + status)

    def test_runtime_and_bus(self):
        directory = Mock(st_uid=1000, st_mode=stat.S_IFDIR | 0o700)
        socket = Mock(st_uid=1000, st_mode=stat.S_IFSOCK | 0o600)
        with (patch.object(j.os, "getuid", return_value=1000),
              patch.dict(j.os.environ, XDG_RUNTIME_DIR="/run/user/1000", DBUS_SESSION_BUS_ADDRESS="private fixture")):
            with patch.object(Path, "lstat", side_effect=[directory, socket]):
                self.assertEqual(j.user_bus("preflight"), "unix:path=/run/user/1000/bus")
            for phase in j.PHASES:
                for cause, replies in (
                    ("runtime.missing", [FileNotFoundError()]),
                    ("runtime.invalid", [Mock(st_uid=1001, st_mode=directory.st_mode)]),
                    ("runtime.invalid", [Mock(st_uid=1000, st_mode=stat.S_IFDIR | 0o755)]),
                    ("bus.missing", [directory, FileNotFoundError()]),
                    ("bus.invalid", [directory, Mock(st_uid=1001, st_mode=socket.st_mode)]),
                    ("bus.invalid", [directory, Mock(st_uid=1000, st_mode=stat.S_IFLNK)]),
                ):
                    def check(root, manager):
                        with patch.object(Path, "lstat", side_effect=replies):
                            j.manager_identity(manager.call, phase)

                    with self.subTest(phase=phase, cause=cause), patch.object(s, "exercise", check):
                        self.check_case(phase + "." + cause)
            for path, cause in (("", "missing"), ("/private/fixture", "invalid")):
                with patch.dict(j.os.environ, XDG_RUNTIME_DIR=path):
                    self.check_case("preflight.runtime." + cause)
            self.run_command.assert_not_called()

    def test_bus_diagnostics(self):
        for phase in j.PHASES:
            def check(root, manager):
                j.manager_identity(manager.call, phase)

            with (patch.object(s, "exercise", check), patch.object(j, "user_bus", return_value="fixture"),
                  patch.object(j.os, "getuid", return_value=1000)):
                def reply(stdout="", stderr="", code=0):
                    return subprocess.CompletedProcess([], code, stdout, stderr)

                for index, label in enumerate(j.QUERIES):
                    for cause, result in (
                        ("transport", reply("", "Failed to connect to bus: private fixture", 1)),
                        ("denied", reply("", "Call failed: Access denied", 1)),
                        ("nonzero", reply("", "private fixture", 1)),
                        ("nonzero", reply("", "", 1)),
                        ("invalid", reply("private fixture")),
                        ("unavailable", OSError("private fixture")),
                        ("timeout", subprocess.TimeoutExpired("private fixture", 6)),
                        ("no-owner" if label in ("owner", "owner-recheck") else "nonzero",
                         reply("", "Call failed: org.freedesktop.DBus.Error.NameHasNoOwner", 1)),
                    ):
                        with self.subTest(phase=phase, label=label, cause=cause):
                            self.run_command.side_effect = [reply(x) for x in BUS_REPLIES[:index]] + [result]
                            self.check_case(f"{phase}.{label}.{cause}")
                for cause, index, value in (
                    ("uid.mismatch", 2, "u 1001"), ("pid.invalid", 3, "u 0"),
                    ("owner-recheck.changed", 4, 's ":1.13"'), ("main-pid.mismatch", 5, "43"),
                ):
                    self.run_command.side_effect = [reply(x) for x in BUS_REPLIES[:index]] + [reply(value)]
                    self.check_case(phase + "." + cause)
                self.run_command.side_effect = [reply(x) for x in BUS_REPLIES] + [reply("42")]
                with patch.object(Path, "read_text", return_value="private fixture"):
                    self.check_case(phase + ".boot.invalid")

    def test_unavailable_system_record_never_replaces_bus(self):
        with (patch.object(j, "user_bus", return_value="fixture"),
              patch.object(j.os, "getuid", return_value=1000),
              patch.object(Path, "read_text", return_value="a"*32)):
            call = Mock(side_effect=[*BUS_REPLIES, j.Unsupported("main-pid.nonzero")])
            self.assertEqual(j.manager_identity(call, "preflight"), IDENTITY)
            self.assertEqual(call.call_args.args[0], ["systemctl", "--system", "show",
                                                      "user@1000.service", "--property=MainPID", "--value"])

    def test_recovery_identity_fields(self):
        for phase in ("pre-relaunch", "post-recovery"):
            for index, field in enumerate(("owner", "uid", "pid", "boot", "broker")):
                changed = list(IDENTITY)
                changed[index] = "private fixture"

                def check(root, manager):
                    reader = j.Reader(Fixture.unit, IDENTITY)
                    reader.check_identity(manager, phase)

                with (self.subTest(phase=phase, field=field), patch.object(s, "exercise", check),
                      patch.object(j, "manager_identity", return_value=tuple(changed))):
                    self.check_case(f"{phase}.{field}.changed")
