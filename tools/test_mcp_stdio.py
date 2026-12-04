"""Run the installed stdio integration fixture."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from runpy import run_path
import subprocess
import sys
from threading import Lock
from time import monotonic
from types import SimpleNamespace
import unittest


FIXTURE = Path(__file__).resolve().parents[1] / "tests/integration/mcp_stdio.py"


def run_group(number, names, output_lock):
    started = monotonic()
    with output_lock:
        print(f"Installed MCP group {number} starting {len(names)} cases.", flush=True)
    with subprocess.Popen(
        [sys.executable, "-I", FIXTURE, "-v", *names], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    ) as worker:
        for line in worker.stdout:
            with output_lock:
                print(f"MCP group {number} | {line}", end="", flush=True)
        status = worker.wait()
    with output_lock:
        print(f"Installed MCP group {number} finished in {monotonic() - started:.3f}s with exit {status}.", flush=True)
    return status


def run_two_groups():
    module_name = "taskboard_stdio_fixture"
    module = SimpleNamespace(**run_path(str(FIXTURE), run_name=module_name))
    tests = unittest.defaultTestLoader.loadTestsFromModule(module)
    names = [case.id().removeprefix(f"{module_name}.") for group in tests for case in group]
    if not names:
        raise RuntimeError("No installed MCP cases were discovered.")
    output_lock = Lock()
    with ThreadPoolExecutor(max_workers=2) as pool:
        workers = [pool.submit(run_group, number, group, output_lock)
                   for number, group in enumerate((names[::2], names[1::2]), start=1) if group]
        statuses = [worker.result() for worker in workers]
    return int(any(statuses))


if __name__ == "__main__":
    if sys.argv[1:] == ["--two-workers"]:
        raise SystemExit(run_two_groups())
    run_path(str(FIXTURE), run_name="__main__")
