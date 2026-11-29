"""Emit counts-only evidence from the signed, disposable installer fixture."""

import argparse
from functools import partial
import json
import os
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

from checkout import ROOT, add_packages, add_tests


def witness(expected_commit):
    git = ["git", "--no-optional-locks", "-C", str(ROOT)]
    revision = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    changed = subprocess.check_output([*git, "status", "--porcelain"], text=True)
    if revision != expected_commit or changed:
        raise ValueError("The checked runtime source is unavailable.")

    add_packages("client", "cli", "server")
    add_tests()
    from test_tasks_snapshot_upload import SnapshotUploadTest

    case = SnapshotUploadTest()
    with TemporaryDirectory(dir=ROOT) as root:
        temporary = partial(TemporaryDirectory, dir=root)
        with patch("test_tasks_service.TemporaryDirectory", temporary):
            try:
                case.setUp()
                evidence = case.installer_cutoff_witness()
            finally:
                cleaned = case.doCleanups()
        if not cleaned:
            raise RuntimeError("The disposable cleanup could not be verified.")
    if os.path.exists(root):
        raise RuntimeError("The disposable cleanup could not be verified.")
    return {**evidence, "source_commit": revision, "disposable_cleanup_verified": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-commit", required=True, help="Full checked source commit.")
    args = parser.parse_args()
    try:
        evidence = witness(args.expected_commit)
    except (AssertionError, OSError, RuntimeError, ValueError, subprocess.CalledProcessError):
        print(json.dumps({"coverage": "unverified", "marker_matches": None}))
        return 1
    print(json.dumps(evidence))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
