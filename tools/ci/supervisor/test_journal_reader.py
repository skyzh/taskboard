"""Synthetic streams only. Never query a journal, bus or running unit."""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import journal_reader as j
import report_check
import supervisor as s
from test_report_check import wrapper_rows
from test_supervisor import Fixture, proof


IDENTITY = (":1.12", "1000", "42", "a"*32)


def record(n, result="exit-code", **changes):
    raw = dict(_COMM="systemd", _BOOT_ID="a"*32, _UID="1000", _PID="42", USER_UNIT=Fixture.unit,
               USER_INVOCATION_ID=f"{n:032x}", UNIT_RESULT=result, __CURSOR=f"secret-cursor-{n}",
               __MONOTONIC_TIMESTAMP=str(n*5000000+100000), MESSAGE="private fixture text")
    return (json.dumps({**raw, **changes})+"\n").encode()


FIRST = record(1)
LAST = record(5, "start-limit-hit")
WARNING = record(5, "exit-code", CODE_FUNC="unit_test_start_limit",
                 MESSAGE="fixture.service: Start request repeated too quickly.")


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

    def run_case(self, data=FIRST+LAST, exercise=s.exercise):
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
            return exercise(self.root, self.manager, self.manager.wait, lambda _: None, lambda _: True)
        finally:
            if self.process.poll.return_value is None:
                self.process.terminate.assert_called_once()
            self.process.wait.assert_called()
            self.process.stdout.close.assert_called_once()
            self.process.stderr.close.assert_called_once()
            self.assertTrue(self.manager.cleaned)

    def shutdown_case(self, code, reason=None):
        # Use the actual probe serializer and the hosted step validator.
        def replay(root, manager):
            return self.run_case()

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
        self.assertEqual(len(self.manager.commands), 1 if code else 2)
        self.assertNotIn("private fixture", raw)
        return actual, raw

    def test_shutdown_success(self):
        self.tail = [None, record(5, "other", __CURSOR="extra"), b""]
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
        with self.assertRaisesRegex(j.Unsupported, "discontinuous"):
            self.run_case()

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

    def test_bus_identity(self):
        with patch.object(j.os, "getuid", return_value=1000), patch.object(Path, "read_text", return_value="a"*32):
            def query(uid="1000", owner=":1.12"):
                return Mock(side_effect=['s ":1.12"', "u "+uid, "u 42", f's "{owner}"'])
            self.assertEqual(self.identity_original(query()), IDENTITY)
            for call in (query(uid="2"), query(owner=":1.13")):
                with self.assertRaises(j.Unsupported):
                    self.identity_original(call)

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
                with self.assertRaises(j.Failure):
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
            ("bus-identity", lambda root, m: j.manager_identity(m.call)),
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
                with self.subTest(stage=stage, cause=cause), patch.object(s, "exercise", action):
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
              patch.object(s.Manager, "observe", side_effect=j.Unsupported("bus-identity.timeout"))):
            self.run_command.side_effect = OSError("private fixture")
            self.check_case("cleanup could not be verified", code=1, forced=True)

    def test_unknown_and_mismatched_categories(self):
        for code, error, wrong in ((77, j.Unsupported, "relaunch.nonzero"), (1, j.Failure, "launch.nonzero")):
            status = "unsupported" if code == 77 else "fail"
            for reason in (wrong, "version.missing-id", "runner.timeout", "missing.private",
                           "launch.timeout\nprivate fixture", "private fixture"):
                with self.subTest(reason=reason), patch.object(s, "exercise", side_effect=error(reason)):
                    self.check_case("other probe " + status, code=code)
                    raw = json.dumps(dict(status=status, reason=reason, forced_cleanup=False))
                    self.assertEqual(report_check.check(raw, code)["reason"], "other probe " + status)
