"""Refresh enabled Taskboard extensions once on an initialized shared ledger."""

import argparse
from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path

from taskboard_server.paths import CHECKOUT, PACKAGE
from tasks_core import live_board_url
from tasks_extensions import EVENTS, configuration
from tasks_github import GitHubReader
from tasks_github_auth import read_github_token
from tasks_github_budget import ScheduledReadBudget
from tasks_github_extensions import refresh
from tasks_stamp import StampReader, refresh_approvals
from tasks_storage import Postgres, open_sqlite, write


def refresh_projects(db, configured, url, release, budget, after_refresh, *, discovery=None):
    """Run one refresh and its optional follow-up with a common read budget."""
    report = refresh(db, GitHubReader(transport=budget.send, token=budget.token), configured,
                     release_source=release, board_url=url, require_reads=budget.require, report_coverage=True)
    coverage = report.get("merge_coverage")
    if isinstance(coverage, dict) and all(type(coverage.get(k)) is int and coverage[k] >= 0
                                          for k in ("stale", "unknown_age")):
        warning = "stale" if coverage["stale"] else "unknown_age" if coverage["unknown_age"] else None
        report["merge_discovery_warning"] = warning
        if discovery is not None:
            # Capture only these counts before intake, which can fail independently.
            discovery.update(merge_discovery_warning=warning,
                             merge_coverage={"stale": coverage["stale"], "unknown_age": coverage["unknown_age"]})
    if after_refresh and not report["errors"] and not report.get("deferred"):
        report["main_ci"] = after_refresh(db, configured, budget, url)
    return report


def hourly_configuration():
    """Apply only the scheduled T check policy to a fresh copy of the serving rules."""
    from taskboard_server.main_ci import PROJECT, REPO

    configured = configuration(os.environ.get("TASKS_PROJECT_EXTENSIONS"))
    override = os.environ.get("TASKS_HOURLY_T_CI_JOBS")
    if override is None:
        return configured
    rule = configured.get(PROJECT, {}).get(EVENTS)
    if not rule or rule.repository != REPO:
        raise ValueError("Hourly CI requires the existing Project T repository binding.")
    policy = configuration(json.dumps({PROJECT: {EVENTS: {
        "repository": REPO, "ci_jobs": json.loads(override),
    }}}))[PROJECT][EVENTS]
    configured[PROJECT][EVENTS] = replace(rule, ci_jobs=policy.ci_jobs, tracked_checks=policy.tracked_checks)
    return configured


def _deferred_status(stage, now, reason, retry_at):
    """Keep only known budget signals in the private operator snapshot."""
    status = {"status": "deferred", "at": now, "stage": stage}
    if reason in ("github_rate_limited", "github_headroom_reserved", "github_headroom_unavailable",
                  "github_shared_budget_exhausted", "github_shared_budget_unavailable"):
        status["reason"] = reason
    # Provider deadlines are Unix seconds, never booleans, strings or milliseconds.
    if type(retry_at) is int and now < retry_at <= 253402300799:  # through 9999-12-31 UTC
        status["retry_at"] = retry_at
    return status


class HourlyExtensions:
    """Coalesce missed hours into one refresh under the elected job owner."""

    key = "extensions-last-completed-at"

    def __init__(self, runtime, clock):
        self.runtime = runtime
        self.clock = clock
        self.status = {"status": "starting"}

    def tick(self):
        self.stage = "refresh"
        self.discovery = {}
        now = int(self.clock())
        with self.runtime.connection() as db:
            last = db.execute("SELECT value FROM board_settings WHERE key = ?", (self.key,)).fetchone()
            if last and int(last[0]) + 3600 > now:
                return {"status": "completed", "at": int(last[0])}
            configured = hourly_configuration()
            url = live_board_url(db)
            if not configured or not url:
                raise ValueError("Configure project extensions on the initialized board.")
            callback = None
            folder = os.environ.get("TASKS_MAIN_CI_STATE")
            if folder:
                from taskboard_server.main_ci_extension import intake

                def callback(db, configured, budget, board):
                    self.stage = "intake"
                    return intake(db, configured, budget, board, directory=Path(folder))
            # The Pi extension tick uses public reads, even if the web app has a token.
            budget = ScheduledReadBudget(db, connection=self.runtime.connection)
            report = refresh_projects(db, configured, url, CHECKOUT or PACKAGE, budget, callback,
                                      discovery=self.discovery)
            if report["errors"]:
                return {"status": "failed", "at": now, "stage": "refresh", **self.discovery}
            ci = report.get("main_ci")
            deferred = report.get("deferred")
            if deferred:
                details = deferred if isinstance(deferred, dict) else {}
                return {**_deferred_status("refresh", now, details.get("reason"), details.get("retry_at")),
                        **self.discovery}
            if isinstance(ci, dict) and ci.get("deferred"):
                return {**_deferred_status("intake", now, ci["deferred"], ci.get("retry_at")), **self.discovery}
            self.stage = "checkpoint"
            with write(db):
                db.execute("""INSERT INTO board_settings (key, value) VALUES (?, ?)
                              ON CONFLICT (key) DO UPDATE SET value = excluded.value""", (self.key, str(now)))
            return {"status": "completed", "at": now, **self.discovery}

    def run(self, stop):
        while not stop.is_set():
            try:
                self.status = self.tick()
            except Exception:
                # Keep provider payloads, cursor contents and private paths out of status.
                self.status = {"status": "failed", "at": int(self.clock()), "stage": self.stage, **self.discovery}
            stop.wait(max(1, self.status["at"] + 3600 - self.clock()))


def main(*, after_refresh=None):
    parser = argparse.ArgumentParser(description=__doc__)
    ledger = parser.add_mutually_exclusive_group(required=True)
    ledger.add_argument("--db", type=Path, help="Path to the existing shared SQLite ledger.")
    ledger.add_argument("--postgres", action="store_true", help="Use TASKS_POSTGRES_DSN.")
    parser.add_argument("--active-release", type=Path,
                        help="The operator's active release directory for verified Pi deployment evidence.")
    parser.add_argument("--stamp-pull", help="Read the formal Stamp approvals for this linked GitHub pull request.")
    args = parser.parse_args()
    try:
        configured = configuration(os.environ.get("TASKS_PROJECT_EXTENSIONS"))
        if not configured:
            raise ValueError("Configure enabled projects with TASKS_PROJECT_EXTENSIONS.")
        if args.postgres:
            dsn = os.environ.get("TASKS_POSTGRES_DSN")
            if not dsn:
                raise ValueError("Set TASKS_POSTGRES_DSN in the operator environment.")
            db = Postgres(dsn)
        else:
            path = args.db.expanduser().resolve()
            if not path.is_file():
                raise ValueError("Select an existing shared SQLite ledger.")
            db = open_sqlite(path)
        with closing(db):
            url = live_board_url(db)
            if not url:
                raise ValueError("Initialize the shared board before refreshing its extensions.")
            if args.stamp_pull:
                report = {"stamp": refresh_approvals(db, StampReader(), configured, args.stamp_pull), "errors": []}
            else:
                token = read_github_token(os.environ.get("TASKS_GITHUB_TOKEN_FILE"))
                report = refresh_projects(db, configured, url, args.active_release, ScheduledReadBudget(db, token=token),
                                          after_refresh)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"Refresh Taskboard extensions: {error}\n")
    print(json.dumps(report, sort_keys=True))
    return int(bool(report["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
