"""Offline checks of the workflow's evidence boundary, without a user manager."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import report_check as check
import supervisor as probe
from test_supervisor import Fixture, proof


def wrapper_rows():
    # Lens's accelerated manager fixture deliberately skips real waits. Give
    # wrapper tests their own host timeline with stop-post and restart delays.
    with TemporaryDirectory() as directory, patch("subprocess.run", side_effect=AssertionError):
        root = Path(directory)
        manager = Fixture(root)
        manager.expected = probe.seed(root)
        rows = probe.exercise(root, manager, manager.wait, lambda _: None, lambda _: True)
    for row, at in zip(rows, (5, 13, 21, 29, 37, 51.1234567), strict=True):
        row["at"] = at
    rows[-1]["manager_exit"]["ExecMainExitTimestampMonotonic"] = "52000000"
    return rows


def checked(raw, code):
    return check.check(raw, code, start_ns=4_000_000_000, end_ns=56_000_000_000)


class ReportTests(unittest.TestCase):
    def setUp(self):
        rows = wrapper_rows()
        self.report = dict(status="pass", collected=True, base=probe.BASE,
                           limit="start-limit-hit", invocations=rows, journal=proof(rows))
        self.raw = json.dumps(self.report)

    def reject(self, raw, code=0):
        with self.assertRaises((ValueError, probe.Failure, probe.Unsupported)):
            checked(raw, code)

    def test_valid(self):
        self.assertEqual(checked(self.raw, 0), self.report)

    def test_quiet_interval_boundaries(self):
        rows = self.report["invocations"]
        rows[-2]["at"] = 37.1234567
        for at, ok in ((37.1334567, False), (43.1234566, False),
                       (43.1234567, True), (43.1234568, True)):
            with self.subTest(at=at):
                rows[-1]["at"] = at
                self.report["journal"] = proof(rows)
                raw = json.dumps(self.report)
                if ok:
                    checked(raw, 0)
                else:
                    self.reject(raw)

    def test_exit_bucket_boundaries(self):
        row = self.report["invocations"][-1]
        for ready in (51.123456, 51.1234567):
            row["at"] = ready
            for us in (1, 1000000, 51123455, 51123456, 51123457):
                with self.subTest(ready=ready, us=us):
                    row["manager_exit"]["ExecMainExitTimestampMonotonic"] = str(us)
                    raw = json.dumps(self.report)
                    if us >= 51123456:
                        checked(raw, 0)
                    else:
                        self.reject(raw)

    def test_clock_source(self):
        with patch.object(check.sys, "platform", "linux"), patch.object(check.time, "get_clock_info") as info:
            info.return_value.implementation = "unknown"
            self.assertIsNone(check.clock_ns())
            info.return_value.implementation = "clock_gettime(CLOCK_MONOTONIC)"
            with patch.object(check.time, "clock_gettime_ns", return_value=123) as read:
                self.assertEqual(check.clock_ns(), 123)
                read.assert_called_once_with(check.time.CLOCK_MONOTONIC)
        with patch.object(check.sys, "platform", "other"):
            self.assertIsNone(check.clock_ns())

    def test_clock_window(self):
        for begin, end in ((None, None), (False, 56000000000), (5000000001, 56000000000),
                           (0, 51999999999), (56000000000, 0)):
            with self.subTest(begin=begin, end=end), self.assertRaises(ValueError):
                check.check(self.raw, 0, start_ns=begin, end_ns=end)
        check.check(self.raw, 0, start_ns=5000000000, end_ns=52000000000)

    def test_contradictions(self):
        self.reject('{"status":"pass","collected":true}')
        self.reject(json.dumps(dict(self.report, invocations=[])))
        self.reject(json.dumps(dict(self.report, limit="wrong")))
        self.reject(self.raw.replace('"ExecMainStatus": "0"', '"ExecMainStatus": "3"'))
        self.reject('{"status":"fail",' + self.raw[1:])

    def test_duplicate_keys_at_each_level(self):
        for key in ("status", "pid", "policy", "Result"):
            with self.subTest(key=key):
                self.reject(self.raw.replace(f'"{key}":', f'"{key}": null, "{key}":', 1))

    def test_strict_values(self):
        for bad in ("true", "null", '"5"', "NaN", "Infinity", "-Infinity", "1e999", "-1"):
            with self.subTest(bad=bad):
                self.reject(self.raw.replace('"at": 5,', f'"at": {bad},', 1))
        for field, bad in (("pid", True), ("pid", 1.5), ("pid", 0), ("ready", 1),
                           ("invocation", 1), ("invocation", "0"*32), ("at", True)):
            changed = deepcopy(self.report)
            changed["invocations"][0][field] = bad
            self.reject(json.dumps(changed))
        self.reject(json.dumps(dict(self.report, base="a"*40)))
        self.reject(json.dumps(dict(self.report, collected=1)))
        self.reject(self.raw.replace('"collected": true, ', ""))
        self.reject(self.raw.replace('"ExecMainStatus": "0"', '"ExecMainStatus": 0'))
        self.reject(self.raw[:-1])

    def test_independent_inputs_and_sequence(self):
        rows = self.report["invocations"]
        self.reject(self.raw.replace(rows[0]["expected"]["mode"], "a"*64))
        self.reject(self.raw.replace(rows[1]["invocation"], rows[0]["invocation"]))
        self.reject(json.dumps(dict(self.report, invocations=rows[:5])))
        rows[5]["at"] = rows[4]["at"]
        self.reject(json.dumps(self.report))

    def test_missing_or_unconfirmed_exit(self):
        with patch.object(probe, "recovered_exit", return_value=False):
            self.reject(self.raw)
        self.reject(self.raw.replace('"SubState": "stop-post"', '"SubState": "dead"'))
        del self.report["invocations"][-1]["manager_exit"]
        self.reject(json.dumps(self.report))

    def test_unsupported_and_cleanup_failure(self):
        for code, status, reason in ((77, "unsupported", "missing manager record"),
                                     (1, "fail", "cleanup could not be verified")):
            raw = json.dumps(dict(status=status, reason=reason, forced_cleanup=False))
            self.assertEqual(checked(raw, code)["status"], status)
            self.reject(raw)
            self.reject(self.raw, code)
            self.reject(raw, 1 if code == 77 else 77)
