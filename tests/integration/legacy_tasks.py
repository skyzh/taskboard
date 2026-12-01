"""Seed and inspect historical SQLite ledgers in checkout tests."""

from pathlib import Path
import sys


LEGACY_TASKS = Path(__file__).resolve()

if __name__ == "__main__":
    sys.path.insert(0, str(LEGACY_TASKS.parents[2]))
    from tools.checkout import add_packages

    add_packages("client", "cli", "server")

from taskboard_cli import main
from taskboard_cli.arguments import SQLITE_OPERATORS


def operator_command(arguments):
    command = next(argument for argument in arguments if argument != "--offline")
    return command in SQLITE_OPERATORS or command == "recurring-tick"


def legacy_main(argv=None):
    return main(argv, _fixture_direct_tasks=True)


if __name__ == "__main__":
    raise SystemExit(legacy_main())
