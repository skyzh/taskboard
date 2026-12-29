"""Run Taskboard's checkout tests by component."""

import argparse
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from backend_suite import collect, execution_errors, select
from checkout import add_packages, add_tests


class CountedResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed = 0
        self.started = []
        self.sqlite_opens = set()
        self.current = None
        sys.addaudithook(self.audit)

    def audit(self, event, args):
        if self.current and event == "sqlite3.connect":
            self.sqlite_opens.add(self.current)

    def stopTest(self, test):
        self.current = None
        super().stopTest(test)

    def startTest(self, test):
        self.current = test.id()
        self.started.append(self.current)
        super().startTest(test)

    def addSuccess(self, test):
        self.passed += 1
        super().addSuccess(test)


def parse_shard(value):
    try:
        index, total = map(int, value.split("/"))
    except ValueError as error:
        raise argparse.ArgumentTypeError("Use INDEX/TOTAL for the PostgreSQL shard.") from error
    if not 1 <= index <= total:
        raise argparse.ArgumentTypeError("The shard index must be between 1 and TOTAL.")
    return index, total


@dataclass
class TestRun:
    counts: Counter
    skips: list
    started: list
    sqlite_opens: set

    @classmethod
    def from_result(cls, result):
        return cls(Counter(
            ran=result.testsRun,
            passed=result.passed,
            failed=len(result.failures),
            errors=len(result.errors),
            expected=len(result.expectedFailures),
            unexpected=len(result.unexpectedSuccesses),
        ), [(case.id(), reason) for case, reason in result.skipped], result.started, result.sqlite_opens)

    def complete(self, *, require_no_skips):
        return (
            self.counts["ran"]
            and not any(self.counts[name] for name in ("failed", "errors", "unexpected"))
            and (not require_no_skips or not self.skips)
        )


def run_postgres_group(test_names, dsn, options):
    add_packages("client", "cli", "server")
    add_tests()
    cases = select(collect(test_names), dsn, None)
    output = StringIO()
    result = unittest.TextTestRunner(stream=output, **options).run(unittest.TestSuite(cases))
    return TestRun.from_result(result), output.getvalue()


def run_postgres_groups(cases, dsn, options, jobs):
    names = [case.id() for case in cases]
    groups = [names[index::jobs] for index in range(min(jobs, len(names)))]
    combined = TestRun(Counter(), [], [], set())
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        runs = [pool.submit(run_postgres_group, group, dsn, options) for group in groups]
        for index, run in enumerate(runs, start=1):
            result, output = run.result()
            combined.counts.update(result.counts)
            combined.skips.extend(result.skips)
            combined.started.extend(result.started)
            combined.sqlite_opens.update(result.sqlite_opens)
            print(f"PostgreSQL group {index}/{len(groups)}", file=sys.stderr)
            print(output, file=sys.stderr, end="")
    return combined


def report_results(backend, discovered, expected, result, summary_path):
    errors = execution_errors(expected, result.started)
    counts = result.counts
    lines = [
        f"Discovered {discovered}, selected {len(expected)}, ran {counts['ran']}, passed {counts['passed']}, "
        f"failed {counts['failed']}, errors {counts['errors']}, skipped {len(result.skips)}, "
        f"expected failures {counts['expected']}, unexpected successes {counts['unexpected']}.",
    ]
    if any(name.endswith(".test_legacy_next_and_paginated_list_against_project_service") for name in expected):
        artifact = "configured" if os.environ.get("TASKS_TEST_LEGACY_CLI") else "unavailable. Public queue contract only"
        lines.extend(["", f"Legacy CLI artifact replay {artifact}."])
        print(lines[-1], flush=True)
    if result.skips:
        lines.extend(["", "Runtime skips", ""])
        lines.extend(f"- `{name}` — {reason}" for name, reason in result.skips)
    print(f"{backend}: {lines[0]}", flush=True)
    if backend == "postgres":
        # An import fixture can legitimately use both engines. Surface the IDs
        # without logging database paths or counting them as PostgreSQL proof.
        heading = f"Cases opening SQLite in the PostgreSQL test process ({len(result.sqlite_opens)})"
        print(heading, flush=True)
        lines.extend(["", heading, ""])
        lines.extend(f"- `{name}`" for name in sorted(result.sqlite_opens))
    for error in errors:
        print(error, file=sys.stderr)
        lines.append(f"- {error}")
    if summary_path:
        with summary_path.open("a", encoding="utf-8") as summary:
            summary.write("\n".join([f"### Backend tests on {backend}", "", *lines, "", ""]))
    return not errors


def run(args, backend, dsn, runner_options):
    cases = collect(args.tests)
    discovered = len(cases)
    if args.inventory:
        args.inventory.write_text(json.dumps([case.id() for case in cases]), encoding="utf-8")
    if args.collect_only:
        print(f"{backend}: collected {discovered} cases")
        return True
    cases = select(cases, dsn, args.shard)
    expected = [case.id() for case in cases]
    if args.jobs > 1 and backend == "postgres":
        result = run_postgres_groups(cases, dsn, runner_options, args.jobs)
    else:
        suite = unittest.TestSuite(cases)
        del cases
        result = TestRun.from_result(unittest.TextTestRunner(**runner_options).run(suite))
    accounted = report_results(backend, discovered, expected, result, args.matrix_summary)
    return accounted and result.complete(require_no_skips=args.require_no_skips or backend == "postgres")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tests", nargs="*", help="Optional unittest test names.")
    parser.add_argument("--backend", choices=("sqlite", "postgres", "both"), default="both",
                        help="Run both engines by default. Use sqlite for an offline check.")
    parser.add_argument("--jobs", type=int, default=1, help="Run PostgreSQL fixture groups in parallel processes.")
    parser.add_argument("--shard", type=parse_shard, metavar="INDEX/TOTAL",
                        help="Run one disjoint shard of the selected PostgreSQL cases.")
    parser.add_argument("--collect-only", action="store_true", help="Compare discovery inventories without executing.")
    parser.add_argument("--inventory", type=Path, help="Write all collected test IDs before sharding.")
    parser.add_argument("--matrix-summary", type=Path, help="Append test counts and runtime skips to a Markdown report.")
    parser.add_argument("--require-no-skips", action="store_true", help="Require every selected test to run.")
    parser.add_argument("--durations", type=int, metavar="N", help="Report the N slowest tests on Python 3.12 or newer.")
    args = parser.parse_args()
    if args.jobs < 1 or (args.jobs > 1 and args.backend == "sqlite"):
        parser.error("--jobs must be positive and parallel jobs require --backend postgres.")
    if args.shard is not None and args.backend != "postgres":
        parser.error("--shard requires --backend postgres.")
    runner_options = {"verbosity": 1, "resultclass": CountedResult}
    if args.durations is not None:
        if args.durations < 1:
            parser.error("--durations requires a positive count")
        if sys.version_info < (3, 12):
            parser.error("--durations requires Python 3.12 or newer")
        runner_options["durations"] = args.durations
    add_packages("client", "cli", "server")
    add_tests()
    dsn = os.environ.get("TASKBOARD_TEST_POSTGRES_DSN")
    if args.backend != "sqlite" and not dsn:
        parser.error("Set TASKBOARD_TEST_POSTGRES_DSN to a disposable database or choose --backend sqlite.")
    if args.backend == "both":
        # Fresh interpreters isolate import-time skips, globals and fixture lifetimes.
        with tempfile.TemporaryDirectory() as tmp:
            statuses = []
            for backend in ("sqlite", "postgres"):
                command = [sys.executable, "-B", *(f"-W{option}" for option in sys.warnoptions),
                           __file__, *sys.argv[1:], "--backend", backend,
                           "--inventory", str(Path(tmp, backend))]
                if backend == "sqlite":
                    command.extend(["--jobs", "1"])
                statuses.append(subprocess.run(command, check=False).returncode)
            if not all(Path(tmp, name).exists() for name in ("sqlite", "postgres")):
                parser.error("An engine did not produce a discovery inventory.")
            inventory = Path(tmp, "sqlite").read_bytes()
            if inventory != Path(tmp, "postgres").read_bytes():
                parser.error("Collected test IDs differ between engines.")
            if args.inventory:
                args.inventory.write_bytes(inventory)
            return any(statuses)
    if args.backend == "sqlite":
        os.environ.pop("TASKBOARD_TEST_POSTGRES_DSN", None)
        os.environ.pop("TASKBOARD_ATTACHMENTS_TEST_DSN", None)
    else:
        os.environ["TASKBOARD_ATTACHMENTS_TEST_DSN"] = dsn
    try:
        return not run(args, args.backend, dsn if args.backend == "postgres" else None, runner_options)
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    sys.exit(main())
