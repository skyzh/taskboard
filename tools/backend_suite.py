"""Discover identical test IDs on both engines and account for each selected case."""

from collections import Counter
from pathlib import Path
import sys
import unittest

if __package__:
    from .checkout import RETAINED_OPERATOR, ROOT, TEST_DIRS, retained_operator_registered
else:
    from checkout import RETAINED_OPERATOR, ROOT, TEST_DIRS, retained_operator_registered


def test_cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from test_cases(item)
        else:
            yield item


def collect(names):
    loader = unittest.TestLoader()
    if names:
        suite = loader.loadTestsFromNames(names)
    else:
        suite = unittest.TestSuite(loader.discover(str(ROOT / directory)) for directory in TEST_DIRS)
    if loader.errors:
        raise ValueError("\n".join(loader.errors))
    cases = list(test_cases(suite))
    if not names:
        expected = {
            path.resolve() for top in ("packages", "tests")
            for path in (ROOT / top).rglob("test*.py")
        }
        operator = ROOT / RETAINED_OPERATOR
        if operator in expected and retained_operator_registered((ROOT / ".github/workflows/ci.yml").read_text()):
            expected.remove(operator)
        found = {Path(sys.modules[case.__module__].__file__).resolve() for case in cases}
        missing = sorted(str(path.relative_to(ROOT)) for path in expected - found)
        if missing:
            raise ValueError("No collected tests from: " + ", ".join(missing))
    ids = [case.id() for case in cases]
    duplicates = [name for name, count in Counter(ids).items() if count > 1]
    if duplicates:
        raise ValueError("Duplicate test IDs: " + ", ".join(duplicates))
    if not ids:
        raise ValueError("No tests collected.")
    return cases


def select(cases, dsn, shard):
    if shard:
        index, total = shard
        cases = cases[index - 1::total]
    if dsn:
        for case in cases:
            case.postgres_dsn = dsn
    return cases


def execution_errors(expected, started):
    missing = Counter(expected) - Counter(started)
    extra = Counter(started) - Counter(expected)
    return [*(f"Did not start: {key}" for key in missing), *(f"Unexpected start: {key}" for key in extra)]
