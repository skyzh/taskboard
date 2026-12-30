"""Route completed Taskboard main CI failures using the Mac's existing signed sessions."""

import argparse
from datetime import date
from functools import partial
import json
from pathlib import Path
import subprocess

from github_main import GitHubRateLimited, read_github, respect_rate_limit
from local_queue import queue_lock
from publish_receipt import signed_in_service
from taskboard_server.main_ci import ACTIONS as ACTIONS, API as API, REPO as REPO, WORKFLOW as WORKFLOW
from taskboard_server.main_ci import poll, public_github_read as public_read


def github_read(path, *, paginate=False):
    command = ["gh", "api", path]
    if paginate:
        command.extend(["--paginate", "--slurp"])
    result = subprocess.run(command, capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise ValueError("GitHub CLI did not return a successful response.")
    return json.loads(result.stdout)


def public_github_read(path, *, paginate=False, read=None):
    read = read_github if read is None else read
    return public_read(path, paginate=paginate, read=read)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True, help="Private, dedicated watcher state directory.")
    parser.add_argument("--since", type=date.fromisoformat, required=True, help="Monitor runs created on or after this UTC date.")
    parser.add_argument("--board", required=True, help="HTTPS Taskboard base URL.")
    parser.add_argument("--owner", required=True, help="Exact signed owner ID from Taskboard context.")
    parser.add_argument("--service", default="tasks-board")
    parser.add_argument("--public-github", action="store_true", help="Read public GitHub REST without a GitHub login.")
    parser.add_argument("--github-backoff-file", type=Path,
                        help="Existing deploy runner’s private github-rate-limit.json path.")
    parser.add_argument("--apply", action="store_true", help="Enable signed writes. Omit for read-only preview.")
    args = parser.parse_args()
    if args.github_backoff_file is not None and not args.public_github:
        parser.error("--github-backoff-file requires --public-github.")
    read = public_github_read if args.public_github else github_read
    if args.github_backoff_file is not None:
        read = partial(public_github_read,
                       read=respect_rate_limit(read_github, args.github_backoff_file, persist=args.apply))
    try:
        state = args.state / "main-ci.json"
        options = {"since": args.since.isoformat(), "board": args.board, "owner": args.owner, "dry_run": not args.apply}
        invoke = signed_in_service(args.service)
        if args.apply:
            args.state.mkdir(mode=0o700, parents=True, exist_ok=True)
            with queue_lock(args.state):
                results = poll(read, invoke, state, **options)
        else:
            results = poll(read, invoke, state, **options)
    except GitHubRateLimited as error:
        print(json.dumps({"dry_run": not args.apply, "status": "rate-limited", "retry_at": error.retry_at}))
        return 75
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Taskboard main CI watcher: {error}\n")
    print(json.dumps({"dry_run": not args.apply, "observations": results}))


if __name__ == "__main__":
    raise SystemExit(main())
