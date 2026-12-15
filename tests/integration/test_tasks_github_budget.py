"""Exercise optional GitHub headroom, backoff and durable cue retention."""

from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import time
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

from tasks_extensions import configuration
from github_merge_fixture import merged_event, merged_pull
from tasks_github import GitHubReader
from tasks_github_auth import GitHubRequestBudgetDeferred, shared_github_rest_budget
from tasks_github_budget import ScheduledReadBudget
from tasks_github_extensions import refresh
from tasks_github_webhooks import pending
from test_tasks_github_webhooks import SECRETS, deliver
import test_tasks_service as fixtures


MERGED = merged_pull(4, "2026-11-25T09:00:00Z", head={"sha": "f" * 40})
TIMELINE = [merged_event("a" * 40, MERGED["merged_at"])]
CI = {"check_runs": [{
    "id": 42, "name": "Portable checks", "status": "completed", "conclusion": "success",
    "head_sha": "f" * 40, "completed_at": "2026-11-25T08:59:00Z",
    "app": {"slug": "github-actions"},
}]}
RESET = 1500


def headers(remaining, reset=RESET):
    return {"X-RateLimit-Resource": "core", "X-RateLimit-Remaining": str(remaining),
            "X-RateLimit-Reset": str(reset)}


def quota(remaining, reset=RESET):
    return 200, {}, {"resources": {"core": {"remaining": remaining, "reset": reset}}}


class GitHubBudgetTest(fixtures.BackendTestCase):
    sqlite_only = {
        "test_configured_events_and_signed_fetch_defer_if_the_ledger_disappears":
            "The signed in-process GitHub fetch uses the SQLite-only service reader.",
    }

    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.config = configuration(json.dumps({
            "T": {"github-status": True, "github-events": {"repository": "example/board", "ci_jobs": {}}},
        }))
        github = None if self.postgres_dsn else GitHubReader()
        self.app = self.board.app(github=github, portal_reader=True, project_extensions=self.config,
                                  github_webhook_secrets=SECRETS)
        self.owner, _ = self.board.login(self.app, "Avery")
        self.reads = []
        self.api_versions = []

    def link(self, number, *, queue=True):
        self.board.action(self.owner, "create-task", {"title": f"Check pull {number}", "step": "Read CI."})
        self.board.action(self.owner, "link-github", {
            "id": f"T-{number - 3}", "github_url": f"https://github.com/example/board/pull/{number}",
        })
        if queue:
            deliver(self.board, self.app.test_client(), "pull_request", {
                "repository": {"full_name": "example/board"}, "action": "synchronize", "number": number,
                "pull_request": {"number": number, "head": {"sha": "f" * 40}},
            }, number)

    def tick(self, replies, *, now=1000, token=None, **options):
        responses = iter(replies)

        def transport(request):
            if token is not None:
                self.assertEqual(urlsplit(request.full_url).netloc, "api.github.com")
                self.assertEqual(request.unredirected_hdrs["Authorization"], f"Bearer {token}")
            self.reads.append(urlsplit(request.full_url).path)
            self.api_versions.append(request.get_header("X-github-api-version"))
            return next(responses)

        with closing(self.board.connect()) as db:
            budget = ScheduledReadBudget(db, transport=transport, clock=lambda: now, token=token)
            outcome = refresh(db, GitHubReader(transport=budget.send, token=token), self.config,
                              board_url=fixtures.ORIGIN + fixtures.BASE, require_reads=budget.require, **options)
        self.assertEqual(list(responses), [])
        return outcome

    def saved(self):
        with closing(self.board.connect()) as db:
            states = [tuple(row) for row in db.execute(
                "SELECT state, merge_commit FROM github_source_status ORDER BY source_id",
            )]
            cues = [row["source_key"] for row in pending(db, 10)]
            observations = [row["observation"] for row in db.execute(
                "SELECT observation FROM extension_deliveries ORDER BY task_id, observation",
            )]
        return states, cues, observations

    def test_preflight_reserves_eight_plus_metadata_and_ci_reads(self):
        self.link(4)
        original = self.saved()
        deferred = self.tick([(200, headers(9), quota(60)[2])])
        self.assertEqual(deferred["deferred"], {"reason": "github_headroom_reserved", "retry_at": RESET})
        self.assertEqual((self.reads, self.saved()), (["/rate_limit"], original))

        results = self.tick([quota(11), (200, headers(10), MERGED), (200, headers(9), TIMELINE), (200, headers(8), CI)])
        self.assertEqual((results["sources"], results["activity"], results["errors"]), (1, 1, []))
        self.assertEqual(self.saved()[:2], ([("merged", "a" * 40)], []))

    def test_timeline_reserves_ci_and_defers_without_spending_deploy_headroom(self):
        self.link(4)
        original = self.saved()
        result = self.tick([quota(10), (200, headers(9), MERGED)])
        self.assertEqual(result["deferred"], {"reason": "github_headroom_reserved", "retry_at": RESET})
        self.assertEqual(self.reads, ["/rate_limit", "/repos/example/board/pulls/4"])
        self.assertEqual(self.saved(), original)

    def test_missing_timeline_does_not_drop_ci_or_confirm_a_merge(self):
        self.link(4)
        result = self.tick([quota(11), (200, headers(10), MERGED), (403, headers(9), None), (200, headers(8), CI)])
        self.assertEqual(result["errors"], [{"source": "example/board#4", "error": "github_access_denied"}])
        self.assertEqual(self.saved(), ([("merged", None)], [], ["github:ci-job:42:2026-11-25T08:59:00Z"]))

    def test_each_extra_timeline_page_counts_toward_the_source_budget(self):
        self.link(4)
        self.link(5)
        last = {"Link": '<https://api.github.com/repositories/1/issues/4/timeline?page=9>; rel="last"'}
        with patch("tasks_github_extensions._SOURCE_READ_BUDGET", 5):
            result = self.tick([
                quota(13), (200, headers(12), MERGED), (200, {**headers(11), **last}, []),
                (200, headers(10), TIMELINE), (200, headers(9), []), (200, headers(8), CI),
            ])
        self.assertEqual((result["sources"], result["errors"]), (1, []))
        self.assertEqual(self.saved()[:2], ([("merged", "a" * 40)], ["example/board#5"]))
        self.assertEqual(self.reads.count("/repos/example/board/issues/4/timeline"), 3)

    def test_exhausted_source_budget_preserves_the_cue_and_ci_for_a_partial_timeline(self):
        self.link(4)
        last = {"Link": '<https://api.github.com/repositories/1/issues/4/timeline?page=9>; rel="last"'}
        with patch("tasks_github_extensions._SOURCE_READ_BUDGET", 3):
            result = self.tick([
                quota(11), (200, headers(10), MERGED), (200, {**headers(9), **last}, TIMELINE),
                (200, headers(8), CI),
            ])
        self.assertEqual(result["errors"], [{"source": "example/board#4", "error": "github_merge_page_limit"}])
        self.assertEqual(self.saved(), ([("merged", None)], ["example/board#4"], ["github:ci-job:42:2026-11-25T08:59:00Z"]))
        result = self.tick([quota(11), (200, headers(10), MERGED), (200, headers(9), TIMELINE), (200, headers(8), CI)])
        self.assertEqual(result["errors"], [])
        self.assertEqual(self.saved(), (
            [("merged", "a" * 40)], [], ["github:ci-job:42:2026-11-25T08:59:00Z", "merged:" + "a" * 40],
        ))

    def test_scheduled_events_use_the_same_token_for_quota_and_source_reads(self):
        self.config = configuration(json.dumps({"T": {"github-status": True, "github-events": {
            "repository": "example/board", "merge": {}, "ci_jobs": {},
        }}}))
        self.link(4)
        results = self.tick([quota(11), (200, headers(10), MERGED), (200, headers(9), TIMELINE), (200, headers(8), CI)],
                            token="fixture_read_token")
        self.assertEqual((results["sources"], results["activity"], results["errors"]), (1, 1, []))
        self.assertEqual(self.reads, [
            "/rate_limit", "/repos/example/board/pulls/4", "/repos/example/board/issues/4/timeline",
            f"/repos/example/board/commits/{'f' * 40}/check-runs",
        ])
        self.assertEqual(self.api_versions, ["2026-03-10"] * 4)
        self.assertEqual(self.saved()[2], ["github:ci-job:42:2026-11-25T08:59:00Z", "merged:" + "a" * 40])
        with closing(self.board.connect()) as db:
            self.assertEqual(db.execute("SELECT merged_at FROM github_source_status").fetchone()[0],
                             MERGED["merged_at"])

    def test_shared_budget_counts_the_quota_probe_and_retains_work_on_deferral(self):
        self.link(4)
        original = self.saved()
        quota_response = MagicMock()
        quota_response.__enter__.return_value = quota_response
        quota_response.headers = headers(20)
        quota_response.getcode.return_value = 200
        quota_response.read.return_value = b"{}"
        limiter, opener = Mock(), Mock()
        limiter.reserve.side_effect = [None, GitHubRequestBudgetDeferred("github_shared_budget_exhausted", 1300)]
        opener.open.return_value = quota_response
        with (closing(self.board.connect()) as db,
              patch("tasks_github.shared_github_rest_budget", return_value=limiter),
              patch("tasks_github.build_opener", return_value=opener)):
            token = "fixture_read_token"
            budget = ScheduledReadBudget(db, clock=lambda: 1000, token=token)
            outcome = refresh(db, GitHubReader(transport=budget.send, token=token), self.config,
                              board_url=fixtures.ORIGIN + fixtures.BASE, require_reads=budget.require)
        self.assertEqual(outcome["deferred"], {"reason": "github_shared_budget_exhausted", "retry_at": 1300})
        self.assertEqual(limiter.reserve.call_count, 2)
        limiter.reserve.assert_called_with("events", authenticated=True)
        opener.open.assert_called_once()
        self.assertTrue(opener.open.call_args.args[0].full_url.endswith("/rate_limit"))
        self.assertEqual(self.saved(), original)

    def test_configured_events_and_signed_fetch_defer_if_the_ledger_disappears(self):
        self.link(4)
        original = self.saved()
        home = self.board.scratch / "github-fixture"
        directory = home / ".local/state/taskboard"
        directory.mkdir(mode=0o700, parents=True)
        ledger = directory / "github-rest-budget.sqlite3"
        ledger.touch(mode=0o600)
        (directory / "github-rest-budget.enabled").touch(mode=0o600)
        retained = directory / "retained.sqlite3"
        with (patch.object(Path, "home", return_value=home), patch("tasks_github.build_opener") as opener,
              closing(self.board.connect()) as db):
            shared_github_rest_budget().reserve("deploy", authenticated=True)
            with closing(sqlite3.connect(ledger)) as attempts, attempts:
                attempts.executemany(
                    "INSERT INTO github_rest_attempts VALUES (?, 'deploy', 0)", [(time.time(),)] * 999,
                )
            ledger.rename(retained)
            budget = ScheduledReadBudget(db, token="fixture_read_token")
            reader = GitHubReader(transport=budget.send, token="fixture_read_token")
            outcome = refresh(db, reader, self.config, board_url=fixtures.ORIGIN + fixtures.BASE,
                              require_reads=budget.require)
            self.assertEqual(outcome["deferred"], {"reason": "github_shared_budget_unavailable", "retry_at": None})
            response = self.board.action(self.owner, "fetch-github", {"id": "T-1"}, status=503)
            self.assertEqual(response["error"], "GitHub fetching is deferred by the shared request budget.")

            retained.rename(ledger)
            with self.assertRaisesRegex(GitHubRequestBudgetDeferred, "github_shared_budget_exhausted"):
                shared_github_rest_budget().reserve("events", authenticated=False)
            opener.assert_not_called()
        self.assertEqual(self.saved(), original)

    def test_invalid_headroom_does_not_mark_status_or_acknowledge_cue(self):
        self.link(4)
        original = self.saved()
        results = self.tick([quota(True)])
        self.assertEqual(results["deferred"], {"reason": "github_headroom_unavailable", "retry_at": None})
        self.assertEqual((self.reads, self.saved()), (["/rate_limit"], original))

    def test_headroom_falls_mid_source_and_preserves_completed_work(self):
        self.link(4)
        self.link(5)
        result = self.tick([
            quota(20), (200, headers(19), MERGED), (200, headers(18), TIMELINE), (200, headers(17), CI),
            (200, headers(8), {**MERGED, "number": 5}),
        ])
        self.assertEqual((result["sources"], result["activity"]), (1, 1))
        self.assertEqual(result["deferred"], {"reason": "github_headroom_reserved", "retry_at": RESET})
        states, cues, observations = self.saved()
        self.assertEqual(states, [("merged", "a" * 40)])
        self.assertEqual(cues, ["example/board#5"])
        self.assertEqual(len(observations), 2)
        self.assertEqual(self.reads[-1], "/repos/example/board/pulls/5")

    def test_backoff_leaves_interrupted_cue_and_prevents_early_provider_retry(self):
        self.link(4)
        first = self.tick([quota(20), (200, headers(19), MERGED),
                           (429, {**headers(0, 1120), "Retry-After": "70"}, None)])
        self.assertEqual(first["deferred"], {"reason": "github_rate_limited", "retry_at": 1120})
        self.assertEqual(self.saved(), ([], ["example/board#4"], []))
        reads = self.reads[:]
        self.assertEqual(self.tick([], now=1119), first)
        self.assertEqual(self.reads, reads)
        result = self.tick([quota(11), (200, headers(10), MERGED), (200, headers(9), TIMELINE), (200, headers(8), CI)], now=1120)
        self.assertEqual(result["sources"], 1)
        self.assertEqual(self.saved()[1], [])

    def test_secondary_limit_in_forbidden_body_uses_one_minute_backoff(self):
        self.link(4)
        opener = Mock()
        quota_response = MagicMock()
        quota_response.__enter__.return_value = quota_response
        quota_response.headers = headers(20)
        quota_response.getcode.return_value = 200
        quota_response.read.return_value = b"{}"
        limited = HTTPError(
            "https://api.github.com/repos/example/board/pulls/4", 403, "Forbidden", headers(19),
            BytesIO(b'{"message":"You have exceeded a secondary rate limit."}'),
        )
        opener.open.side_effect = [quota_response, limited]
        with closing(self.board.connect()) as db, patch("tasks_github.build_opener", return_value=opener):
            budget = ScheduledReadBudget(db, clock=lambda: 1000)
            result = refresh(db, GitHubReader(transport=budget.send), self.config,
                             board_url=fixtures.ORIGIN + fixtures.BASE, require_reads=budget.require)
        self.assertEqual(result["deferred"], {"reason": "github_rate_limited", "retry_at": 1060})
        self.assertEqual(opener.open.call_count, 2)
        self.assertEqual(self.saved(), ([], ["example/board#4"], []))
        self.assertEqual(self.tick([], now=1059), result)

    def test_pi_comparison_stops_at_the_same_reserve(self):
        self.config = configuration(json.dumps({"T": {"github-status": True, "github-events": {
            "repository": "example/board", "deployment": {"provider": "pi", "environment": "Production"},
        }}}))
        self.link(4, queue=False)
        mounted = {"commit": "b" * 40, "deployed_at": "2026-11-25T09:01:00Z"}
        with patch("tasks_github_extensions.release_info", return_value=mounted):
            result = self.tick([quota(10), (200, headers(9), MERGED), (200, headers(8), TIMELINE)], release_source=Path("fixture"))
        self.assertEqual((result["sources"], result["deployments"]), (1, 0))
        self.assertEqual(result["deferred"], {"reason": "github_headroom_reserved", "retry_at": RESET})
        self.assertEqual(self.reads, ["/rate_limit", "/repos/example/board/pulls/4",
                                      "/repos/example/board/issues/4/timeline"])
