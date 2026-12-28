"""Offline only. No command, manager, network or Linux unit is used."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import supervisor as s


def immediate(check, seconds, reason, error=s.Failure):
    if not check():
        raise error(reason)


def proof(rows):
    def event(index, result):
        row = rows[index]
        return dict(scope="a"*64, invocation=row["invocation"], result=result,
                    us=int(row["at"] * 1000000) + 1, cursor=str(index+1)*64)
    return dict(scope="a"*64, exits=[], control=event(0, "exit-code"), limit=event(4, "start-limit-hit"))


class Fixture:
    unit = "fixture.service"

    def __init__(self, root):
        self.root = root
        self.commands = []
        self.count = 0
        self.cleaned = False
        self.attested = []
        self.limit = True
        self.collected = True
        self.extra = False

    def preflight(self):
        pass

    def emit(self, expected):
        self.count += 1
        row = s.probe(self.root, expected, f"{self.count:032x}")
        row.update(at=32 if self.count == 6 else self.count * 5, pid=1000+self.count)
        with (self.root / "events").open("a") as f:
            f.write(json.dumps(row) + "\n")

    def launch(self, expected):
        self.commands.append(s.command(self.root, self.unit, expected))
        self.emit(expected)

    def attest(self, row):
        self.attested.append(row["pid"])

    def exit_state(self):
        assert (self.root / "finish").exists()
        return dict(InvocationID=f"{self.count:032x}", ExecMainPID=str(1000+self.count),
                    SubState="stop-post", ExecMainCode="1", ExecMainStatus="0",
                    ExecMainExitTimestampMonotonic="33000000", Result="success")

    def observe(self):
        return contextlib.nullcontext(self)

    def check_identity(self, manager, phase):
        pass

    def pump(self):
        pass

    def evidence(self, rows):
        self.reason = "journal event missing"
        self.proof = proof(rows)
        return self.limit

    def absent(self):
        return self.collected

    def wait(self, check, seconds, reason, error=s.Failure):
        if self.count == 1 and (self.root / "policy").read_bytes() == s.INVALID:
            for _ in range(4 + self.extra):
                self.emit(self.expected)
        immediate(check, seconds, reason, error)

    def cleanup(self):
        self.cleaned = True


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.fake = Fixture(self.root)
        self.fake.expected = s.seed(self.root)
        block = patch("supervisor.subprocess.run", side_effect=AssertionError("offline only"))
        block.start()
        self.addCleanup(block.stop)

    def exercise(self, pause=lambda _: None, gone=lambda _: True):
        return s.exercise(self.root, self.fake, self.fake.wait, pause, gone)

    def test_cycle(self):
        rows = self.exercise()
        self.assertEqual([r["ready"] for r in rows], [True]+[False]*4+[True])
        self.assertEqual(rows[-1]["manager_exit"], self.fake.exit_state())
        first, last = self.fake.commands
        self.assertIn("--property=ExecStopPost=/usr/bin/sleep 3", first)
        self.assertEqual(first, last)
        self.assertEqual(first[:4], ["systemd-run", "--user", "--collect", "--unit=fixture.service"])
        for p in ("Type=exec", "Restart=on-failure", "RestartSec=5s", "StartLimitIntervalSec=2min",
                  "StartLimitBurst=5", "StartLimitAction=none", "TimeoutStopSec=15s"):
            self.assertIn("--property="+p, first)
        self.assertEqual(self.fake.attested, [1001, 1006])
        self.assertTrue(self.fake.cleaned)

    def test_no_manager(self):
        with patch.object(self.fake, "preflight", side_effect=s.Unsupported("no user bus")):
            with self.assertRaises(s.Unsupported):
                self.exercise()
        self.assertFalse(self.fake.commands)

    def test_missing_limit(self):
        self.fake.limit = False
        with self.assertRaises(s.Unsupported):
            self.exercise()
        self.assertTrue(self.fake.cleaned)
        self.assertEqual(len(self.fake.commands), 1)

    def test_not_collected(self):
        self.fake.collected = False
        with self.assertRaisesRegex(s.Failure, "still loaded"):
            self.exercise()
        self.assertTrue(self.fake.cleaned)

    def test_extra_restart(self):
        self.fake.extra = True
        with self.assertRaisesRegex(s.Failure, "count"):
            self.exercise()

    def test_survivor(self):
        with self.assertRaisesRegex(s.Failure, "survived"):
            self.exercise(gone=lambda _: False)

    def test_store_write(self):
        with self.assertRaisesRegex(s.Failure, "store changed"):
            self.exercise(pause=lambda _: (self.root / "ledger").write_text("changed"))

    def test_pin_change_before_restore(self):
        with self.assertRaisesRegex(s.Failure, "restore inputs"):
            self.exercise(pause=lambda _: (self.root / "selected").write_text("changed"))
        self.assertEqual(len(self.fake.commands), 1)

    def test_each_input_required(self):
        for key in s.INPUTS:
            with self.subTest(key=key):
                expected = s.seed(self.root)
                (self.root / key).unlink()
                self.assertFalse(s.probe(self.root, expected, "x")["ready"])
        expected = s.seed(self.root)
        for key in ("mode", "approval"):
            (self.root / key).unlink()
        self.assertFalse(s.probe(self.root, expected, "x")["ready"])

    def test_evidence_rejection(self):
        rows = self.exercise()
        for key, value, error in (("invocation", "", s.Unsupported),
                                  ("invocation", rows[0]["invocation"], s.Failure),
                                  ("at", 6, s.Failure), ("ready", True, s.Failure),
                                  ("expected", {}, s.Failure), ("actual", {}, s.Failure)):
            with self.subTest(key=key), self.assertRaises(error):
                s.validate([rows[0], {**rows[1], key: value}, *rows[2:]], self.fake.expected, True)

    def test_cleanup_failure(self):
        with patch.object(self.fake, "cleanup", side_effect=s.Unsupported):
            with self.assertRaisesRegex(s.Failure, "cleanup"):
                self.exercise()

    def test_child_exit_codes(self):
        args = [self.fake.expected[k] for k in s.INPUTS]
        with contextlib.chdir(self.root), patch.dict(s.os.environ, INVOCATION_ID="1"*32):
            (self.root / "policy").write_bytes(s.INVALID)
            self.assertEqual(s.child(args), 3)
            (self.root / "policy").write_bytes(s.VALID)
            (self.root / "finish").touch()
            self.assertEqual(s.child(args), 0)
        self.assertEqual([r["ready"] for r in s.read_rows(self.root)], [False, True])

    def test_attest_requires_effective_arguments(self):
        m = s.Manager(self.root)
        m.argv = ["python", "probe", "expected"]
        row = {"pid": 123, "invocation": "1"*32}
        response = "MainPID=123\nActiveState=active\nInvocationID=" + row["invocation"]
        with patch.object(m, "ctl", return_value=response), patch.object(Path, "read_bytes") as read:
            read.return_value = b"python\0probe\0expected\0"
            m.attest(row)
            read.return_value = b"python\0probe\0"
            with self.assertRaisesRegex(s.Failure, "flags"):
                m.attest(row)
        with patch.object(m, "ctl", return_value="MainPID=123"):
            with self.assertRaises(s.Unsupported):
                m.attest(row)

    def exit_case(self, error, **changes):
        original = self.fake.exit_state
        with patch.object(self.fake, "exit_state", side_effect=lambda: {**original(), **changes}):
            with self.assertRaises(error):
                self.exercise()
        self.assertEqual(self.fake.count, 6)
        self.assertTrue(self.fake.cleaned)

    def test_disappeared_without_manager_proof(self):
        self.assertTrue(self.fake.absent())
        with patch.object(self.fake, "exit_state", return_value={}):
            with self.assertRaisesRegex(s.Unsupported, "missing recovery exit"):
                self.exercise()
        self.assertTrue(self.fake.cleaned)

    def test_wrong_invocation(self):
        self.exit_case(s.Failure, InvocationID=f"{5:032x}")

    def test_nonzero_exit(self):
        self.exit_case(s.Failure, ExecMainStatus="3")

    def test_wrong_pid(self):
        self.exit_case(s.Failure, ExecMainPID="1005")

    def test_signal_exit(self):
        self.exit_case(s.Failure, ExecMainCode="2")

    def test_default_zero_is_not_exit(self):
        self.exit_case(s.Unsupported, SubState="running", ExecMainCode="0",
                       ExecMainExitTimestampMonotonic="0")

    def test_missing_invocation(self):
        self.exit_case(s.Unsupported, InvocationID="")

    def test_manager_failed(self):
        self.exit_case(s.Failure, Result="exit-code")

    def test_show_parsing(self):
        m = s.Manager(self.root)
        raw = "InvocationID=abc\nExecMainStatus=0\nExecMainCode=1\n"
        with patch.object(m, "ctl", return_value=raw) as ctl:
            self.assertEqual(m.exit_state()["ExecMainStatus"], "0")
            self.assertEqual(ctl.call_args.args[:2], ("show", m.unit))

    def test_default_disabled(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(s.main([]), 77)
        self.assertEqual(json.loads(out.getvalue())["status"], "unsupported")


if __name__ == "__main__":
    unittest.main()
