"""Run the web tools selected by a checkout's own manifest and lockfile."""

import argparse
import json
import os
from pathlib import Path
import re


def dependency_lock(web):
    pin = json.loads((web / "package.json").read_text(encoding="utf-8")).get("packageManager")
    pnpm_lock = web / "pnpm-lock.yaml"
    if pin is None and not pnpm_lock.exists():
        lock = web / "package-lock.json"
    elif isinstance(pin, str) and re.fullmatch(r"pnpm@[0-9]+\.[0-9]+\.[0-9]+", pin):
        lock = pnpm_lock
    else:
        raise ValueError("A pnpm checkout must declare its exact pnpm version in package.json.")
    if not lock.is_file():
        raise ValueError(f"The checked web dependency lock is missing: {lock.name}.")
    return lock, pin


def web_command(web, operation, *, npm="npm", offline=False):
    _, pin = dependency_lock(web)
    cache_only = ["--offline"] if offline else []
    if pin is None:
        if operation == "install":
            return [npm, "ci", "--no-audit", "--no-fund", *cache_only]
        return [npm, "run", operation]
    # npm ships with the pinned Node runtime. Execute the exact tool without
    # installing it globally or falling back to some other pnpm on PATH.
    command = [npm, "exec", "--yes", *cache_only, f"--package={pin}", "--", "pnpm"]
    if operation == "install":
        return [*command, "install", "--frozen-lockfile", *cache_only]
    return [*command, "run", operation]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("web", type=Path)
    parser.add_argument("operation", choices=("install", "build", "build:demo", "lint"))
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--npm", default="npm")
    args = parser.parse_args()
    try:
        command = web_command(args.web, args.operation, npm=args.npm, offline=args.offline)
        os.chdir(args.web)
        os.execvp(command[0], command)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Taskboard web tools: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
