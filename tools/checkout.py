"""Load the source distributions for commands run from a checkout."""

from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[1]


def add_packages(*components):
    sys.path[:0] = [str(ROOT / "packages" / name / "src") for name in components]

TEST_DIRS = (
    "packages/client/tests",
    "packages/cli/tests",
    "packages/server/tests",
    "tests/integration",
)


def add_tests():
    if str(ROOT) not in sys.path:
        sys.path.append(str(ROOT))
    sys.path[:0] = [str(ROOT / directory) for directory in TEST_DIRS]

# The retained worker fixture needs Linux /proc and real process replacement.
# Account for this exact file only while its independent no-skip job exists.
RETAINED_OPERATOR = "tests/fixtures/retained_operator/test_retained_operator.py"


def retained_operator_registered(workflow):
    job = re.search(r"^  retained-operator:\s*?\n((?:    .*\n|\n)*)", workflow + "\n", re.M)
    if not job:
        return False
    lines = [line.partition("#")[0].strip() for line in job[1].splitlines()]
    return (
        "runs-on: ubuntu-24.04" in lines
        and "PYTHONPATH: tests/fixtures/retained_operator:tools/release" in lines
        and "set -eo pipefail" in lines
        and not any(line.startswith(("if:", "continue-on-error:")) for line in lines)
        and any(line.startswith(".venv/bin/python tools/test_python.py --backend sqlite --require-no-skips ")
                and line.endswith(" test_retained_operator |") for line in lines)
    )
