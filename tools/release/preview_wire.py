"""Replay distinct public CLI versions and compare mounted API contracts over seven days."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time

from ci_watch import export_commit, git
from compatibility_fixture import MANIFEST, actions, expect, fixture_server, read_json, verify_contract
from release_compatibility import certificate, client_pair


WEEK = 7 * 24 * 60 * 60
CLIENT = ("tasks", "tools/checkout.py", "packages/cli/src", "packages/client/src")
SERVER = ("packages/server/src", "packages/server/migrations")


def supported_history(history, now):
    # Include the revision still in effect at the start of the window.
    for line in history.splitlines():
        commit, timestamp = line.split()
        yield commit
        if int(timestamp) <= now - WEEK:
            return
    raise ValueError("Fetch the full main history to cover seven days of clients.")


def revisions(repo, base):
    history = git(repo, "log", "--first-parent", "--format=%H %ct", base).decode()
    seen, clients = set(), set()
    for commit in supported_history(history, time.time()):
        tree = git(repo, "ls-tree", commit, *CLIENT, *SERVER)
        if tree not in seen:
            seen.add(tree)
            client = git(repo, "ls-tree", commit, *CLIENT)
            yield commit, client not in clients
            clients.add(client)


def contract(source, root, tls):
    routes = root / "routes.json"
    with fixture_server(sys.executable, source, root / "server", *tls, routes=routes) as mounted:
        manifest = actions(read_json(mounted[0], MANIFEST))
        methods = set(map(tuple, json.loads(routes.read_text())))
        expect(manifest and methods, "Missing API contract.")
        return manifest, methods


def compare(previous, current):
    verify_contract(previous[0], current[0])
    removed = previous[1] - current[1]
    expect(not removed, f"Removed API routes or methods: {sorted(removed)}")


def verify_week(repo, base, candidate, digest, state):
    tls = certificate(state)
    current = contract(candidate, state, tls)

    def replay(item):
        commit, run_cli = item
        with TemporaryDirectory(dir=state) as directory:
            root = Path(directory)
            old = root / "client"
            export_commit(repo, commit, old)
            try:
                compare(contract(old, root, tls), current)
                if run_cli:
                    client_pair(candidate, digest, commit, {"artifact": old, "roles": ["predecessor"]},
                                root / "current", tls, sys.executable)
            except Exception as error:
                raise ValueError(f"Downstream compatibility failed at {commit}: {error}") from error

    cases = list(revisions(repo, base))
    expect(cases, "No downstream revisions selected.")
    print(f"Checking {len(cases)} source versions including {sum(flag for _, flag in cases)} CLIs.", flush=True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(replay, cases))
