"""Compatibility entry point for an offline operator extension tick."""

from functools import partial
import os
from pathlib import Path

from taskboard_server import extension_tick
from taskboard_server.main_ci_extension import intake


def main():
    if os.environ.get("TASKS_JOB_PLAN"):
        raise SystemExit("Use the extensions job in the shared server plan.")
    folder = os.environ.get("TASKS_MAIN_CI_STATE")
    callback = partial(intake, directory=Path(folder)) if folder else None
    return extension_tick.main(after_refresh=callback)


if __name__ == "__main__":
    raise SystemExit(main())
