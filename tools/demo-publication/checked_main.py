"""Use the same protected-main policy as the Taskboard host."""

from pathlib import Path
import os
import sys
from time import monotonic, sleep
from urllib.parse import urlencode

from github_read import read as read_github

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "release"))

from github_main import (  # noqa: E402
    RequiredChecksNotReady, protected_tip, repository_path, required_check_evidence, verify_branch_policy,
)

CHECKS = {"Portable checks": 15368, "SQLite and PostgreSQL preference replay": 15368}
CHECK_WAIT_SECONDS = 600
CHECK_POLL_SECONDS = 30


def allowed(repository, revision, *, automatic=False, read=read_github, clock=monotonic, pause=sleep):
    settings = {"repo": repository, "required_checks": CHECKS}
    deadline = clock() + CHECK_WAIT_SECONDS
    while protected_tip(settings, read) == revision:
        try:
            required_check_evidence(settings, revision, read)
        except RequiredChecksNotReady as error:
            remaining = deadline - clock()
            if not automatic or not error.pending or remaining <= 0:
                raise
            print(f"Waiting for required checks on {revision}.")
            pause(min(CHECK_POLL_SECONDS, remaining))
        else:
            if protected_tip(settings, read) != revision:
                return False
            # Publication pins the exact tip even when PRs may merge without first updating their branches.
            verify_branch_policy(settings, read, strict=False)
            if automatic and already_published(repository_path(settings), revision, read):
                print("This exact revision already has a successful Pages deployment.")
                return False
            return True
    return False


def already_published(repo, revision, read):
    query = urlencode({"sha": revision, "environment": "github-pages", "per_page": 10})
    for deployment in read(f"{repo}/deployments?{query}"):
        if deployment["sha"] != revision or deployment["environment"] != "github-pages":
            continue
        states = read(f"{repo}/deployments/{deployment['id']}/statuses?per_page=1")
        if states and states[0]["state"] == "success" and states[0].get("environment_url", "").startswith("https://"):
            return True
    return False


if __name__ == "__main__":
    current = allowed(os.environ["GITHUB_REPOSITORY"], os.environ["REVISION"],
                      automatic=os.environ["GITHUB_EVENT_NAME"] == "schedule")
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print(f"current={str(current).lower()}", file=output)
    print("Verified protected main." if current else "Skipped this Pages publication.")
