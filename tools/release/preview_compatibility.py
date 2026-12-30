"""Exercise real public clients on a merge preview without issuing release evidence."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from ci_watch import build_checked_commit, git, resolve_commit
from preview_upgrade import verify_engines
from preview_wire import verify_week
from release_compatibility import applicable_public_proof, run_public_matrix, verify_rollback_ledger


# Keep the last supported client across a broken main and intervening merges.
# Advance by review only after its replacement passes protected qualification.
RETAINED = "cc03cbbb03b9c4870eec624d03d8a02c51c43f02"
LIVE = "4fe9bac0937438847c7c765d219aeba1a5b7be2e"
MAIN = "refs/heads/main"


def preview_pair(repo, environment, event):
    kind = environment["GITHUB_EVENT_NAME"]
    candidate = environment["GITHUB_SHA"]
    if event["repository"]["full_name"] != environment["GITHUB_REPOSITORY"]:
        raise ValueError("Wrong preview repository.")
    if kind == "pull_request":
        pr = event["pull_request"]
        base, head = pr["base"]["sha"], pr["head"]["sha"]
        if pr["base"]["ref"] != "main" or environment["GITHUB_REF"] != f"refs/pull/{event['number']}/merge":
            raise ValueError("Use the pull request merge ref into main.")
    elif kind == "merge_group":
        group = event["merge_group"]
        base, head = group["base_sha"], None
        if group["base_ref"] != MAIN or group["head_sha"] != candidate:
            raise ValueError("Wrong merge group.")
    else:
        raise ValueError("Expected a pull request or merge group.")
    for sha in (candidate, base, head if kind == "pull_request" else candidate):
        if not re.fullmatch("[0-9a-f]{40}", sha) or sha == "0" * 40:
            raise ValueError("Expected exact preview revisions.")
    if resolve_commit(repo, "HEAD") != candidate or candidate == base:
        raise ValueError("The checkout must be the merge preview.")
    if head:
        if git(repo, "show", "-s", "--format=%P", candidate).decode().split() != [base, head]:
            raise ValueError("Preview parents differ from the event base and head.")
    else:
        git(repo, "merge-base", "--is-ancestor", base, candidate)
    for prior in (LIVE, RETAINED):
        git(repo, "merge-base", "--is-ancestor", prior, base)
    return candidate, base


def check_main(repo, base):
    if git(repo, "ls-remote", "--exit-code", "origin", MAIN).decode().split() != [base, MAIN]:
        raise ValueError("Main advanced. Rebuild the merge preview before landing.")


def check_pairings(repo, state, candidate, base):
    def build(commit):
        return build_checked_commit(repo, state, commit, sys.executable)["candidate"]

    policy = {"playwright_module": repo / "web/node_modules/playwright/index.mjs"}
    artifacts = state / "artifacts"
    current = build(candidate)
    sources = []
    for commit in dict.fromkeys((base, RETAINED, LIVE)):
        previous = build(commit)
        sources.append(artifacts / previous)
        print(f"Checking preview {candidate} against {commit} ({current} / {previous})", flush=True)
        proof = run_public_matrix(artifacts / current, current, artifacts / previous, previous, policy)
        browser = proof["browser"]["chromium"]
        if not browser or not applicable_public_proof(proof, current, previous, {}, artifacts / previous, browser):
            raise ValueError("Incomplete preview CLI or predecessor browser checks.")

    # Exercise the actual prior build reading a candidate write on a disposable ledger.
    verify_rollback_ledger(sys.executable, sources[0], artifacts / current)
    for previous in sources:
        verify_engines(previous, artifacts / current, state, os.environ["TASKBOARD_TEST_POSTGRES_DSN"])
    verify_week(repo, base, artifacts / current, current, state)


def main():
    repo = Path.cwd()
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    candidate, base = preview_pair(repo, os.environ, event)
    check_main(repo, base)
    with TemporaryDirectory(prefix="taskboard-preview-") as directory:
        check_pairings(repo, Path(directory), candidate, base)
    check_main(repo, base)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print(f"preview={candidate}", file=output)


if __name__ == "__main__":
    try:
        main()
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"Release preview failed: {error}")
