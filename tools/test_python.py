"""Run Taskboard's checkout tests by component."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from io import StringIO
import os
from pathlib import Path
import sys
import unittest

from checkout import ROOT, TEST_DIRS, add_packages, add_tests


class CountedResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed = 0

    def addSuccess(self, test):
        self.passed += 1
        super().addSuccess(test)


def test_cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from test_cases(item)
        else:
            yield item


def select_backend(cases, dsn):
    selected, excluded, separate = [], [], Counter()
    for case in cases:
        if not getattr(case, "backend_matrix", False):
            separate[case.__class__.__module__] += 1
            continue
        method = case.id().rsplit(".", 1)[-1]
        reason = getattr(case, "sqlite_only", {}).get(method)
        if reason:
            excluded.append((case.id(), reason))
            continue
        case.postgres_dsn = dsn
        selected.append(case)
    return selected, excluded, separate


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

    @classmethod
    def from_result(cls, result):
        return cls(Counter(
            ran=result.testsRun,
            passed=result.passed,
            failed=len(result.failures),
            errors=len(result.errors),
            expected=len(result.expectedFailures),
            unexpected=len(result.unexpectedSuccesses),
        ), [(case.id(), reason) for case, reason in result.skipped])

    def complete(self, *, require_no_skips):
        return (
            self.counts["ran"]
            and not any(self.counts[name] for name in ("failed", "errors", "unexpected"))
            and (not require_no_skips or not self.skips)
        )


def run_postgres_group(test_names, dsn, options):
    add_packages("client", "cli", "server")
    add_tests()
    loader = unittest.TestLoader()
    cases = list(test_cases(loader.loadTestsFromNames(test_names)))
    if loader.errors:
        raise RuntimeError("\n".join(loader.errors))
    for case in cases:
        case.postgres_dsn = dsn
    output = StringIO()
    result = unittest.TextTestRunner(stream=output, **options).run(unittest.TestSuite(cases))
    return TestRun.from_result(result), output.getvalue()


def run_postgres_groups(cases, dsn, options, jobs):
    names = [case.id() for case in cases]
    groups = [names[index::jobs] for index in range(min(jobs, len(names)))]
    combined = TestRun(Counter(), [])
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        runs = [pool.submit(run_postgres_group, group, dsn, options) for group in groups]
        for index, run in enumerate(runs, start=1):
            result, output = run.result()
            combined.counts.update(result.counts)
            combined.skips.extend(result.skips)
            print(f"PostgreSQL group {index}/{len(groups)}", file=sys.stderr)
            print(output, file=sys.stderr, end="")
    return combined


def report_results(backend, discovered, selected, result, excluded, separate, summary_path):
    counts = result.counts
    lines = [
        f"Discovered {discovered}, selected {selected}, ran {counts['ran']}, passed {counts['passed']}, "
        f"failed {counts['failed']}, errors {counts['errors']}, skipped {len(result.skips)}, "
        f"expected failures {counts['expected']}, unexpected successes {counts['unexpected']}.",
    ]
    reasons = [f"- `{name}` — {reason}" for name, reason in [*excluded, *result.skips]]
    if reasons:
        lines.extend(["", "Engine exclusions and runtime skips", "", *reasons])
    if separate:
        lines.extend(["", f"Outside the shared PostgreSQL matrix ({separate.total()})", ""])
        lines.extend(f"- `{module}` — {count}" for module, count in sorted(separate.items()))
    print(f"{backend}: {lines[0]}", flush=True)
    if backend == "postgres":
        print(f"SQLite-only {len(excluded)}, outside the shared matrix {separate.total()}.", flush=True)
    if summary_path:
        with summary_path.open("a", encoding="utf-8") as summary:
            summary.write("\n".join([f"### Backend tests on {backend}", "", *lines, "", ""]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tests", nargs="*", help="Optional unittest test names.")
    parser.add_argument("--backend", choices=("sqlite", "postgres"), default="sqlite",
                        help="Use the offline/default suite or run the shared backend cases on disposable PostgreSQL.")
    parser.add_argument("--jobs", type=int, default=1, help="Run PostgreSQL fixture groups in parallel processes.")
    parser.add_argument("--shard", type=parse_shard, metavar="INDEX/TOTAL",
                        help="Run one disjoint shard of the selected PostgreSQL cases.")
    parser.add_argument("--matrix-summary", type=Path, help="Append test counts and exclusions to a Markdown report.")
    parser.add_argument("--require-no-skips", action="store_true", help="Require every selected test to run.")
    parser.add_argument("--durations", type=int, metavar="N", help="Report the N slowest tests on Python 3.12 or newer.")
    args = parser.parse_args()
    if args.jobs < 1 or (args.jobs > 1 and args.backend != "postgres"):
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
    loader = unittest.defaultTestLoader
    if args.tests:
        suite = loader.loadTestsFromNames(args.tests)
    else:
        suite = unittest.TestSuite(loader.discover(str(ROOT / directory)) for directory in TEST_DIRS)
    # Let unittest release completed cases and their fixtures as the suite runs.
    discovered = suite.countTestCases()
    excluded, separate = [], Counter()
    if args.backend == "postgres":
        dsn = os.environ.get("TASKBOARD_TEST_POSTGRES_DSN")
        if not dsn:
            parser.error("Set TASKBOARD_TEST_POSTGRES_DSN to the disposable PostgreSQL test database.")
        if loader.errors:
            for error in loader.errors:
                print(error, file=sys.stderr)
            return 1
        selected, excluded, separate = select_backend(test_cases(suite), dsn)
        if args.shard is not None:
            index, total = args.shard
            selected = selected[index - 1::total]
            print(f"PostgreSQL shard {index}/{total}: {len(selected)} selected cases.", flush=True)
        suite = unittest.TestSuite(selected)
    selected_count = suite.countTestCases()
    if args.jobs > 1:
        result = run_postgres_groups(selected, dsn, runner_options, args.jobs)
    else:
        result = TestRun.from_result(unittest.TextTestRunner(**runner_options).run(suite))
    if args.backend == "postgres" or args.matrix_summary:
        report_results(args.backend, discovered, selected_count, result, excluded, separate, args.matrix_summary)
    require_no_skips = args.require_no_skips or args.backend == "postgres"
    return not result.complete(require_no_skips=require_no_skips)


if __name__ == "__main__":
    raise SystemExit(main())
