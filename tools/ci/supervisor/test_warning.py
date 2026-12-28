"""Fictional inputs only. The expected pins are constants outside the probe."""
import json
from copy import deepcopy
from hashlib import sha256
from unittest.mock import patch
import test_journal_reader as t
import journal_reader as j
import report_check as rc
import warning_model as model

FILES = {"exe": b"synthetic manager", "core": b"synthetic core", "logging": b"synthetic logger"}
MANIFEST = dict(version="fictional-1:1.0-2", variant="prefixed-v1",
                objects={k: sha256(v).hexdigest() for k, v in FILES.items()},
                source=sha256(b"fictional patched source and build configuration").hexdigest(),
                function="unit_test_start_limit", template="{unit}: Start request repeated too quickly.")
OPEN = {name: (1, i, value) for i, (name, value) in enumerate(FILES.items(), 10)}
SNAP = dict(identity=t.IDENTITY, version=MANIFEST["version"], ticks=100,
            maps={k: [(d, i, "executable")] for k, (d, i, _) in OPEN.items()})
EVENT = json.loads(t.WARNING)
del EVENT["UNIT_RESULT"]


def warning(**changes):
    return (json.dumps({**EVENT, **changes}) + "\n").encode()


def sample(phase):
    return deepcopy(SNAP), deepcopy(OPEN), deepcopy(SNAP)

PIN = "2b850408b3ad9f6a9b8bfae90455d8eee841b5404726703315ea8b0f15e101a0"
SCOPE = "a572656e176fa6b4253ff4ce145a5a75f2e2d122338a0bd8500d26a098a0fc49"
ANCHOR = "03561da7f2f5a473276693e11ed9a3a80d7226fe286eb6510e7dc9ab2e78210b"
HASHES = dict(exe="c43c238ce4ff9c26f5a96f60752e36572734cb045f6e36542e91945b244b054a",
              core="ba1a13a414ed668cfee6b6c8215d5e980240da823bd43ca237f1b8a0b0a8f7f7",
              logging="30da15663dcac58f9b1d73f48bccdf20b348e2e899b91e25032d8b0767316daf")
EXPECTED = dict(manifest="2b850408b3ad9f6a9b8bfae90455d8eee841b5404726703315ea8b0f15e101a0",
                source="a84834ca604a021118493af0a390cb0f3937fbe4292c55dda7abb54813d72cc1",
                variant="prefixed-v1", scope=SCOPE,
                samples=[dict(phase=p, anchor=ANCHOR, objects=HASHES)
                         for p in ("preflight", "capture", "post-drain", "pre-relaunch", "post-recovery")])


class Warning(t.unittest.TestCase):
    setUp = t.JournalTests.setUp
    shutdown_case = t.JournalTests.shutdown_case

    def run_case(self, **kw):
        return t.JournalTests.run_case(self, t.FIRST + warning(), **kw)

    def enable(self, sampler=sample, manifest=MANIFEST):
        self.enterContext(patch.object(model, "REVIEW", (manifest, PIN, sampler)))
        self.enterContext(patch.object(rc, "WARNING_PIN", (SCOPE, EXPECTED)))

    def test_report(self):
        self.enable()
        _, raw = self.shutdown_case(0)
        for private in ("fixture.service", "secret-cursor", "unit_test_start_limit", "start-limit-hit",
                        "too quickly", "_PID", "maps", ":1.12", "fictional", "synthetic manager"):
            self.assertNotIn(private, raw)
        report = json.loads(raw)
        self.assertEqual(report["limit"], "manager-warning")
        self.assertEqual(self.manager.attested, [1001, 1006])

        def check(data):
            return rc.check(json.dumps(data), 0, start_ns=4000000000, end_ns=56000000000)

        with patch.object(j, "verify", side_effect=AssertionError):
            check(report)
        with patch.object(rc, "WARNING_PIN", None), self.assertRaises(ValueError):
            check(report)
        for path, value in [
            ("limit", "start-limit-hit"), ("journal.warnings", []),
            ("journal.warnings", 2 * report["journal"]["warnings"]),
            ("journal.limit", {}), ("journal.scope", "a"*64), ("journal.control.us", 10000000),
            ("journal.control.invocation", "b"*32), ("journal.control.result", "other"),
            ("journal.warnings.0.cursor", report["journal"]["control"]["cursor"]),
            ("journal.warnings.0.scope", "a"*64), ("journal.warnings.0.invocation", "c"*32),
            ("journal.warnings.0.us", 24999999), ("journal.warnings.0.us", 26000001),
            ("journal.warnings.0.result", "start-limit-hit"), ("journal.warnings.0.MESSAGE", "private"),
            ("journal.binding.source", "b"*64), ("journal.binding.variant", "other"),
            ("journal.binding.manifest", "a"*64), ("journal.binding.samples", EXPECTED["samples"][:-1]),
            ("journal.binding.samples.2.anchor", "c"*64), ("journal.binding.samples.1.objects.logging", "0"*64),
            ("collected", False), ("invocations.2.ready", True), ("invocations.5.manager_exit.Result", "failed"),
            ("invocations.5.actual.policy", "a"*64), ("invocations.5.at", 30)]:
            obj = cursor = deepcopy(report)
            *names, key = path.split(".")
            for name in names:
                cursor = cursor[int(name) if name.isdigit() else name]
            cursor[key] = value
            with self.subTest(path=path), self.assertRaises((ValueError, j.Failure)):
                check(obj)

    def test_unknown(self):
        with self.assertRaisesRegex(j.Unsupported, "warning only"):
            self.run_case()

    def test_bad_manifest(self):
        self.enable(manifest=dict(MANIFEST, source="f"*64))
        with self.assertRaises(j.Unsupported):
            j.Reader(t.Fixture.unit, t.IDENTITY)

    def test_stream(self):
        self.enable()
        rows = [dict(at=i*5, invocation=f"{i:032x}") for i in range(1, 6)]
        for data in [t.FIRST+warning(UNIT_RESULT=x) for x in ("exit-code", "start-limit-hit", None, "other")] + [
                t.FIRST+warning(CODE_FUNC="other"), t.FIRST+warning(MESSAGE="Start request repeated too quickly."),
                t.FIRST+warning(USER_UNIT="other"), t.FIRST+warning(_PID="55"), t.FIRST+warning(_UID="55"),
                t.FIRST+warning(_BOOT_ID="9"*32), t.FIRST+warning(USER_INVOCATION_ID="a"*32),
                t.FIRST+warning(__CURSOR="secret-cursor-1"), t.FIRST+warning(__MONOTONIC_TIMESTAMP="24999999"),
                t.FIRST+warning()+warning(__CURSOR="second"), t.FIRST+t.LAST+warning(__CURSOR="second"),
                t.FIRST+warning()+t.record(5, "start-limit-hit", __CURSOR="second"),
                t.FIRST+warning()+t.record(5, "success", __CURSOR="late"),
                t.FIRST+warning()+t.record(5, "exit-code", __CURSOR="late"),
                t.FIRST+t.record(1, __CURSOR="again")+warning(), warning(), t.FIRST]:
            with self.subTest(i=len(data)), patch.object(j.time, "monotonic_ns", side_effect=[4000000000]+[60000000000]*4):
                reader = j.Reader(t.Fixture.unit, t.IDENTITY)
                try:
                    for line in data.splitlines():
                        reader.ingest(line)
                    self.assertIsNone(reader.validate_events(rows))
                except (j.Unsupported, j.Failure):
                    pass

    def test_late_conflict(self):
        self.enable()
        self.tail.insert(0, t.record(5, "start-limit-hit", __CURSOR="late"))
        self.shutdown_case(1, "duplicate manager denial")

    def test_object_matrix(self):
        def changed(phase):
            before, opened, after = sample(phase)
            if phase == target:
                if defect in FILES:
                    dev, ino, _ = opened[defect]
                    opened[defect] = (dev, ino, b"different private fixture")
                elif defect == "unavailable":
                    raise PermissionError("private fixture")
                elif defect == "missing":
                    del before["maps"]["logging"]
                elif defect == "ambiguous":
                    before["maps"]["exe"] *= 2
                elif defect == "deleted":
                    before["maps"]["logging"] = [(1, 12, "deleted")]
                elif defect == "inode":
                    before["maps"]["core"] = [(1, 900, "executable")]
                elif defect == "device":
                    before["maps"]["core"] = [(9, 11, "executable")]
                elif defect == "version":
                    before["version"] = "unknown"
                elif defect == "owner":
                    before["identity"] = (":1.50", *t.IDENTITY[1:])
                elif defect == "ticks":
                    before["ticks"] += 1
                elif defect == "during":
                    after["maps"].clear()
                    return before, opened, after
                after = deepcopy(before)
            return before, opened, after

        self.enable(changed)
        for target in model.PHASES:
            for defect in [*FILES, "unavailable", "missing", "ambiguous", "deleted", "inode", "device",
                           "version", "owner", "during", "ticks"]:
                if target == "preflight" and defect == "ticks":
                    continue  # First valid start tick establishes the baseline.
                with self.subTest(target=target, defect=defect), self.assertRaisesRegex(j.Unsupported, "^manager identity unverified$"):
                    reader = j.Reader(t.Fixture.unit, t.IDENTITY)
                    for phase in model.PHASES[1:]:
                        reader.sample(phase)

    def test_unchanged_pid_logger_after_recovery(self):
        def swap(phase):
            before, opened, after = sample(phase)
            if phase == "post-recovery":
                opened["logging"] = (1, 12, b"private fixture")
            return before, opened, after
        self.enable(swap)
        self.shutdown_case(77, "manager identity unverified", launches=2)

    def test_quiet(self):
        self.enable()
        with self.assertRaisesRegex(j.Failure, "store changed"):
            self.run_case(pause=lambda seconds: (self.root / "ledger").write_text("changed"))

    def test_identity(self):
        self.enable()
        def switch(seconds):
            self.assertEqual(seconds, 6)
            self.identity.return_value = (*t.IDENTITY[:-1], "c"*32)
        self.shutdown_case(77, "pre-relaunch.broker.changed", pause=switch)

    def test_collection(self):
        self.enable()
        self.manager.collected = False
        with self.assertRaisesRegex(j.Failure, "still loaded"):
            self.run_case()

    def test_child(self):
        self.enable()
        def exercise(root, manager, wait, pause, gone):
            return t.s.exercise(root, manager, wait, pause, lambda rows: False)
        with self.assertRaisesRegex(j.Failure, "survived"):
            self.run_case(exercise=exercise)

    def test_recovery_exit(self):
        self.enable()
        self.manager.exit_state = lambda: dict(Result="failed")
        with self.assertRaisesRegex(j.Failure, "manager failure"):
            self.run_case()

    def test_final_collection(self):
        self.enable()
        self.manager.absent = lambda: self.manager.count < 6
        with self.assertRaisesRegex(j.Failure, "recovered unit still present"):
            self.run_case()

    def test_final_store(self):
        self.enable()
        previous = self.manager.exit_state
        def changed():
            (self.root / "ledger").write_text("changed")
            return previous()
        self.manager.exit_state = changed
        with self.assertRaisesRegex(j.Failure, "unexpected final"):
            self.run_case()

    def test_restore(self):
        self.enable()
        with self.assertRaisesRegex(j.Failure, "restore inputs"):
            self.run_case(pause=lambda seconds: (self.root / "selected").write_text("changed"))

    def test_no_control(self):
        self.enable()
        with self.assertRaisesRegex(j.Unsupported, "visibility unproven"):
            t.JournalTests.run_case(self, warning())

    def test_independent_pin(self):
        altered = dict(MANIFEST, source="f"*64)
        # Even a probe with its own matching altered pin cannot update the checker.
        self.enterContext(patch.object(model, "REVIEW", (altered, model.digest(model.canonical(altered)), sample)))
        self.enterContext(patch.object(rc, "WARNING_PIN", (SCOPE, EXPECTED)))
        rows = self.run_case()
        report = dict(status="pass", base=t.s.BASE, limit="manager-warning",
                      invocations=rows, collected=True, journal=self.manager.evidence)
        with self.assertRaises(ValueError):
            rc.check(json.dumps(report), 0, start_ns=4000000000, end_ns=56000000000)

    def test_literal_still_separate(self):
        self.enable()
        rows = t.JournalTests.run_case(self, t.FIRST + t.LAST)
        j.verify(self.manager.evidence, rows)
        self.assertEqual(self.manager.evidence["limit"]["result"], "start-limit-hit")
        self.assertNotIn("binding", self.manager.evidence)


def exit_record(n, us, label):
    return t.record(n, __MONOTONIC_TIMESTAMP=str(us), __CURSOR="secret-cursor-" + label)


def replay_case(data, code=1, *, fifth=None, defect=None):
    def replay(self):
        def sampler(phase):
            before, opened, after = sample(phase)
            if phase == "capture" and defect:
                snap = before if defect.startswith("before") else after
                if defect.endswith("ticks"):
                    snap["ticks"] = 100.0
                else:
                    snap["maps"]["exe"] = [(True, 10, "executable")]
            return before, opened, after

        self.enable(sampler)
        if fifth is not None:
            emit = self.manager.emit

            def timed(expected):
                emit(expected)
                if self.manager.count == 5:
                    path = self.root / "events"
                    rows = t.s.read_rows(self.root)
                    rows[-1]["at"] = fifth
                    path.write_text("".join(json.dumps(row) + "\n" for row in rows))

            self.manager.emit = timed
        self.run_case = lambda **kw: t.JournalTests.run_case(self, t.FIRST + data, **kw)
        reason = {0: None, 1: "inconsistent manager evidence", 77: "manager identity unverified"}[code]
        _, raw = self.shutdown_case(code, reason)
        self.assertEqual(self.manager.attested, [1001] if code else [1001, 1006])
        for private in ("secret-cursor", "fixture.service", "too quickly", "maps", "private fixture"):
            self.assertNotIn(private, raw)
    return replay


class Regression(t.unittest.TestCase):
    setUp = t.JournalTests.setUp
    enable = Warning.enable
    shutdown_case = t.JournalTests.shutdown_case
    test_duplicate_fifth = replay_case(exit_record(5, 25010000, "a") + exit_record(5, 25011000, "b") + warning())
    test_duplicate_second = replay_case(exit_record(2, 10010000, "a") + exit_record(2, 10011000, "b") + warning())
    test_foreign = replay_case(exit_record(99, 21000000, "a") + warning())
    test_before_second = replay_case(exit_record(2, 5200000, "a") + warning())
    test_late_second = replay_case(exit_record(2, 15000000, "a") + warning())
    test_after_warning = replay_case(warning() + exit_record(99, 25100000, "a"))
    test_equal_warning = replay_case(exit_record(5, 25100000, "a") + warning())
    test_same_bucket = replay_case(warning(), fifth=25.1000009)
    test_equal_start = replay_case(warning(), fifth=25.1)
    test_next_bucket = replay_case(warning(), 0, fifth=25.0999999)
    test_before_ticks = replay_case(warning(), 77, defect="before ticks")
    test_after_ticks = replay_case(warning(), 77, defect="after ticks")
    test_before_device = replay_case(warning(), 77, defect="before device")
    test_after_device = replay_case(warning(), 77, defect="after device")
    test_intervening = replay_case(b"".join(exit_record(i, i*5000000+1000, "valid"+str(i))
                                            for i in range(2, 6)) + warning(), 0)
    test_sparse = replay_case(exit_record(3, 15010000, "a") + warning(), 0)

    def test_independent_exit_checks(self):
        self.enable()
        data = t.FIRST + exit_record(2, 10010000, "a") + exit_record(5, 25010000, "b") + warning()
        rows = t.JournalTests.run_case(self, data)
        journal = self.manager.evidence
        second, fifth = journal["exits"]
        self.assertEqual([e["invocation"] for e in journal["exits"]],
                         [rows[1]["invocation"], rows[4]["invocation"]])
        for changes in [
            [second, second | dict(cursor="f"*64, us=10011000)],
            [fifth, fifth | dict(cursor="e"*64, us=25011000)],
            [second | dict(invocation=f"{99:032x}", us=21000000)],
            [second | dict(us=5200000)], [second | dict(us=10000000)],
            [second | dict(us=15000000)], [fifth | dict(us=25100000)],
            [second | dict(cursor=journal["control"]["cursor"])],
            [fifth | dict(cursor=journal["warnings"][0]["cursor"])],
            [second, fifth | dict(cursor=second["cursor"])],
            [fifth, second], [second | dict(scope="c"*64)],
            [second | dict(result="other")], [second | dict(us=True)],
            [second | dict(MESSAGE="private fixture")], None,
        ]:
            with self.subTest(changes=changes):
                self.reject_both(journal | dict(exits=changes), rows)
        for i, at in [(0, 5.1000009), (1, 10.0100009), (4, 25.1000009), (4, 25.1)]:
            shifted = deepcopy(rows)
            shifted[i]["at"] = at
            self.reject_both(journal | dict(exits=[] if i == 4 else [second]), shifted)

    def reject_both(self, journal, rows):
        with self.assertRaises(j.Failure):
            j.verify(journal, rows)
        report = dict(status="pass", base=t.s.BASE, limit="manager-warning", collected=True,
                      invocations=rows, journal=journal)
        with patch.object(j, "verify", side_effect=AssertionError), self.assertRaises(ValueError):
            rc.check(json.dumps(report), 0, start_ns=4000000000, end_ns=56000000000)

    def test_drained_exit_after_warning(self):
        self.enable()
        self.tail.insert(0, exit_record(99, 25100000, "late"))
        self.run_case = lambda **kw: t.JournalTests.run_case(self, t.FIRST + warning(), **kw)
        self.shutdown_case(1, "inconsistent manager evidence")
        self.assertEqual(self.manager.attested, [1001])


class BothPaths(t.unittest.TestCase):
    setUp = t.JournalTests.setUp
    enable = Warning.enable
    shutdown_case = t.JournalTests.shutdown_case


def stream_case(kind, middle=b"", *, mask=None, end_us=25100000, drain=False, cleanup=False):
    def replay(self):
        if kind == "manager-warning":
            self.enable()
            last = warning(__MONOTONIC_TIMESTAMP=str(end_us))
        else:
            last = t.record(5, kind, __MONOTONIC_TIMESTAMP=str(end_us))
        if drain:
            self.tail.insert(0, exit_record(99, end_us, "tail"))
        if cleanup:
            def fail():
                self.manager.cleaned = self.manager.forced_cleanup = True
                raise OSError("private fixture")
            self.manager.cleanup = fail
        data = t.FIRST + middle + last
        self.run_case = lambda **kw: t.JournalTests.run_case(self, data, **kw)
        if mask is None:
            reason = "cleanup could not be verified" if cleanup else "inconsistent manager evidence"
            _, raw = self.shutdown_case(1, reason)
            self.assertIs(json.loads(raw)["forced_cleanup"], cleanup)
            self.assertEqual(self.manager.attested, [1001])
            return
        _, raw = self.shutdown_case(0)
        report = json.loads(raw)
        journal = report["journal"]
        self.assertEqual(report["limit"], kind)
        self.assertEqual(self.manager.attested, [1001, 1006])
        self.assertNotIn("secret-cursor", raw)
        self.assertEqual([e["invocation"] for e in journal["exits"]],
                         [f"{i:032x}" for i in range(2, 6) if mask & (1 << (i-2))])
        with patch.object(j, "verify", side_effect=AssertionError("report relied on reader")):
            rc.check(raw, 0, start_ns=4000000000, end_ns=56000000000)
        if mask != 15:
            return

        def reject(bad):
            with self.assertRaises(j.Failure):
                j.verify(bad, report["invocations"])
            with patch.object(j, "verify", side_effect=AssertionError), self.assertRaises(ValueError):
                rc.check(json.dumps(report | dict(journal=bad)), 0, start_ns=4000000000, end_ns=56000000000)

        for i in range(4):
            event = journal["exits"][i]
            lo = (i+2)*5000000
            hi = lo+5000000 if i < 3 else end_us
            for change in (dict(us=lo), dict(us=hi), dict(us=float(event["us"])), dict(us=True),
                           dict(invocation=f"{99:032x}"), dict(cursor=journal["control"]["cursor"]),
                           dict(scope="f"*64), dict(result=kind), dict(MESSAGE="private fixture")):
                bad = deepcopy(journal)
                bad["exits"][i].update(change)
                reject(bad)
        second = journal["exits"][0]
        reject(journal | dict(exits=[second, second | dict(us=10110000, cursor="e"*64)]))
        reject(journal | dict(exits=list(reversed(journal["exits"]))))
        reject({k: v for k, v in journal.items() if k != "exits"})
        bad = deepcopy(journal)
        (bad["limit"] if kind == "start-limit-hit" else bad["warnings"][0])["us"] = 25000000
        bad["exits"] = []
        reject(bad)
    return replay


for label, kind in (("literal", "start-limit-hit"), ("warning", "manager-warning")):
    for mask in range(16):
        middle = b"".join(exit_record(i, i*5000000+1, "valid"+str(i)) for i in range(2, 6)
                          if mask & (1 << (i-2)))
        setattr(BothPaths, f"test_{label}_subset_{mask}", stream_case(kind, middle, mask=mask))
    foreign = exit_record(99, 21000000, "foreign")
    for case, options in {
        "foreign": dict(middle=foreign),
        "duplicate": dict(middle=exit_record(2, 10100000, "a")+exit_record(2, 10200000, "b")),
        "equal": dict(end_us=25000000),
        "next": dict(end_us=25000001, mask=0),
        "lower": dict(middle=exit_record(2, 10000000, "a")),
        "upper": dict(middle=exit_record(2, 15000000, "a")),
        "last": dict(middle=exit_record(5, 25100000, "a")),
        "late": dict(drain=True),
        "cleanup": dict(middle=foreign, cleanup=True),
    }.items():
        setattr(BothPaths, f"test_{label}_{case}", stream_case(kind, **options))


BothPaths.test_literal_mixed_exit = stream_case(
    "start-limit-hit", t.record(5, "exit-code", CODE_FUNC=EVENT["CODE_FUNC"],
                                MESSAGE=EVENT["MESSAGE"], __CURSOR="mixed",
                                __MONOTONIC_TIMESTAMP="25050000"))
BothPaths.test_literal_plain_warning = stream_case(
    "start-limit-hit", warning(__CURSOR="plain", __MONOTONIC_TIMESTAMP="25050000"), mask=0)


class ResultCases(t.unittest.TestCase):
    setUp = t.JournalTests.setUp
    enable = Warning.enable
    shutdown_case = t.JournalTests.shutdown_case


def result_case(kind, phase, value, *, absent=False, cleanup=False):
    def replay(self):
        if kind == "warning":
            self.enable()
            denial = warning()
        else:
            denial = t.LAST
        n, us = {"middle": (2, 10100000), "drain": (5, 25101000)}[phase]
        event = json.loads(t.record(n, value, __CURSOR="secret-cursor-result", __MONOTONIC_TIMESTAMP=str(us)))
        if absent:
            del event["UNIT_RESULT"]
        extra = (json.dumps(event) + "\n").encode()
        data = t.FIRST
        if phase == "drain":
            self.tail.insert(0, extra)
        else:
            data += extra
        data += exit_record(2, 10200000, "two") + denial
        self.run_case = lambda **kw: t.JournalTests.run_case(self, data, **kw)
        if cleanup:
            def fail():
                self.manager.cleaned = self.manager.forced_cleanup = True
                raise OSError("private fixture")
            self.manager.cleanup = fail
        if not absent:
            reason = "cleanup could not be verified" if cleanup else "inconsistent manager evidence"
            _, raw = self.shutdown_case(1, reason)
            self.assertEqual(self.manager.attested, [1001])
            self.assertIs(json.loads(raw)["forced_cleanup"], cleanup)
        else:
            _, raw = self.shutdown_case(0)
            self.assertEqual(self.manager.attested, [1001, 1006])
            report = json.loads(raw)
            with patch.object(j, "verify", side_effect=AssertionError("checker called reader")):
                rc.check(raw, 0, start_ns=4000000000, end_ns=56000000000)
                for key in ("control", "exits", "warnings" if kind == "warning" else "limit"):
                    for bad in ("success", None, ["exit-code"], True, 1, {}, "private fixture"):
                        mutated = deepcopy(report)
                        field = mutated["journal"][key]
                        target = field[0] if isinstance(field, list) else field
                        target["result"] = bad
                        with self.assertRaises(ValueError):
                            rc.check(json.dumps(mutated), 0, start_ns=4000000000, end_ns=56000000000)
        for text in ("private fixture", "secret-cursor", "fixture.service", "UNIT_RESULT"):
            self.assertNotIn(text, raw)
    return replay


for kind in ("literal", "warning"):
    for phase in ("middle", "drain"):
        for label, value in (("success", "success"), ("null", None), ("array", ["exit-code"]),
                             ("bool", True), ("number", 1), ("object", {}), ("unknown", "private fixture"),
                             ("absent", None), ("cleanup", "success")):
            setattr(ResultCases, f"test_{kind}_{phase}_{label}",
                    result_case(kind, phase, value, absent=label == "absent", cleanup=label == "cleanup"))
