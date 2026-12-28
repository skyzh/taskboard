"""Accept only complete evidence from the pinned synthetic supervisor probe."""
from fractions import Fraction
from hashlib import sha256
import json
import math
import re
import sys
import time

import supervisor as probe


BASE = "0d6051d590168297971d5d180d2bf750b6bd7b94"


def expected_inputs():
    # Reconstruct the fixture contract without trusting a reported expected map.
    release = sha256(b"synthetic release").hexdigest().encode()
    policy = b'{"synthetic":true}\n'
    approval = release + b":" + sha256(policy).hexdigest().encode()
    return {name: sha256(value).hexdigest() for name, value in
            dict(mode=b"retained", selected=release, policy=policy, approval=approval).items()}


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def reject_constant(_):
    raise ValueError("nonfinite JSON number")


def require(ok):
    if not ok:
        raise ValueError("invalid supervisor evidence")


# Independently supplied fixture pins only. No real build is accepted.
WARNING_PIN = None


def check_journal(journal, rows, seconds, kind):
    require(isinstance(journal, dict))
    common = {"scope", "control", "exits"}
    if kind == "manager-warning":
        require(WARNING_PIN is not None and journal.keys() == common | {"warnings", "binding"})
        scope, binding = WARNING_PIN
        require(journal["scope"] == scope and journal["binding"] == binding)
        warnings = journal["warnings"]
        require(isinstance(warnings, list) and len(warnings) == 1)
        last = warnings[0]
    else:
        require(kind == "start-limit-hit" and journal.keys() == common | {"limit"})
        scope = journal["scope"]
        require(isinstance(scope, str) and re.fullmatch("[0-9a-f]{64}", scope))
        last = journal["limit"]
    first = journal["control"]
    exits = journal["exits"]
    require(isinstance(exits, list) and len(exits) <= 4)
    starts = [int(at * 1000000) for at in seconds[:5]]
    ids = [r["invocation"] for r in rows[:5]]
    cursors = set()
    previous = -1
    for event in [first, *exits, last]:
        require(isinstance(event, dict) and event.keys() == {"scope", "invocation", "result", "us", "cursor"})
        require(event["scope"] == scope and event["invocation"] in ids
                and type(event["us"]) is int and event["us"] > 0)
        cursor = event["cursor"]
        require(isinstance(cursor, str) and re.fullmatch("[0-9a-f]{64}", cursor) and cursor not in cursors)
        cursors.add(cursor)
        index = ids.index(event["invocation"])
        require(event["us"] > starts[index])
        if event is last:
            require(index == 4 and event["result"] == kind)
        else:
            require(event["result"] == "exit-code" and index > previous)
            require(index == 0 if event is first else index > 0)
            if index < 4:
                require(event["us"] < starts[index + 1])
            previous = index
    require((exits or [first])[-1]["us"] < last["us"]
            and last["us"] + 6000000 <= seconds[5] * 1000000)


def clock_ns():
    # Only the direct Linux hosted VM is in scope. The probe's user manager
    # and its ordinary transient children must share the host time namespace.
    if sys.platform != "linux" or time.get_clock_info("monotonic").implementation != "clock_gettime(CLOCK_MONOTONIC)":
        return None
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)


def check(stdout, code, *, start_ns=None, end_ns=None):
    report = json.loads(stdout, object_pairs_hook=unique, parse_constant=reject_constant)
    require(isinstance(report, dict))
    if code in (77, 1):
        require(report.keys() == {"status", "reason", "forced_cleanup"})
        require(type(report["forced_cleanup"]) is bool)
        require(report["status"] == ("unsupported" if code == 77 else "fail"))
        require(isinstance(report["reason"], str) and report["reason"].strip())
        report["reason"] = probe.public_reason(report["status"], report["reason"])
        return report

    require(code == 0 and report.keys() == {"status", "base", "limit", "collected", "invocations", "journal"})
    require(report["status"] == "pass" and report["base"] == BASE
            and report["collected"] is True)
    rows = report["invocations"]
    require(isinstance(rows, list) and len(rows) == 6)
    fields = {"invocation", "pid", "at", "expected", "actual", "ready"}
    for i, row in enumerate(rows):
        require(isinstance(row, dict) and row.keys() == (fields | {"manager_exit"} if i == 5 else fields))
        require(type(row["pid"]) is int and row["pid"] > 0)
        require(type(row["at"]) in (int, float) and math.isfinite(row["at"]) and row["at"] >= 0)
        require(isinstance(row["invocation"], str) and row["invocation"] != "0" * 32)
    require(type(start_ns) is int and type(end_ns) is int and 0 <= start_ns <= end_ns)
    # Compare decimal seconds without losing a boundary to float subtraction.
    seconds = [Fraction(str(row["at"])) for row in rows]
    require(seconds[-1] - seconds[-2] >= 6)
    require(start_ns <= seconds[0] * 10**9 and seconds[-1] * 10**9 <= end_ns)
    probe.validate(rows, expected_inputs(), recovered=True)
    check_journal(report["journal"], rows, seconds, report["limit"])
    proof = rows[-1]["manager_exit"]
    require(isinstance(proof, dict) and proof.keys() == {
        "InvocationID", "SubState", "ExecMainPID", "ExecMainCode", "ExecMainStatus",
        "ExecMainExitTimestampMonotonic", "Result",
    } and all(isinstance(v, str) for v in proof.values()))
    require(probe.recovered_exit(proof, rows[-1]) is True)
    # ExecMainExitTimestampMonotonic is an integer count of microseconds.
    # Accept the same microsecond bucket, never the preceding one.
    exit_us = int(proof["ExecMainExitTimestampMonotonic"])
    require(int(seconds[-1] * 10**6) <= exit_us <= end_ns // 1000)
    return report
