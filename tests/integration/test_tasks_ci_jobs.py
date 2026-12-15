"""Route completed GitHub Actions jobs to linked tickets without changing task state."""

from contextlib import closing
import json
import unittest
from unittest.mock import patch

from tasks_extensions import configuration
from github_merge_fixture import merged_event, merged_pull
from tasks_github import GitHubReader, RefreshDeferred
from tasks_github_extensions import refresh
from tasks_projects import register
from tasks_storage import write
import test_tasks_service as fixtures


class GitHubCIJobsTest(fixtures.BackendTestCase):
    def test_ci_jobs_are_scoped_and_deduplicated_for_each_pr_head(self):
        fixture = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        configured = configuration(json.dumps({"T": {"github-events": {
            "repository": "example/board", "ci_jobs": {"notify_dri": True},
        }}}))
        app = fixture.app(portal_reader=True, project_extensions=configured)
        owner, _ = fixture.login(app, "Avery")
        other, other_key = fixture.login(app, "Blake")
        fixture.cli("register-project", "COURSE", "Course", "--dri", other_key)
        pull = "https://github.com/example/board/pull/4"
        head, next_head = "a" * 40, "b" * 40
        metadata = {"state": "open", "head": {"sha": head}}

        def check(identity, conclusion, *, sha=head, name="Portable checks", **extra):
            return {
                "id": identity, "name": name, "status": "completed", "conclusion": conclusion,
                "completed_at": "2026-11-22T10:00:00Z", "head_sha": sha, "app": {"slug": "github-actions"},
                "html_url": f"https://github.com/example/board/actions/runs/8/job/{identity}", **extra,
            }

        checks = [
            check(1, "success"),
            check(2, "failure", name="Database replay"),
            {**check(3, None), "status": "queued"},
            check(4, "success", sha=next_head),
            {**check(5, "success"), "app": {"slug": "fixture-approval"}},
            check(6, "cancelled"),
            check(7, "skipped"),
        ]
        reads = []

        def read(request):
            url = request.full_url
            reads.append(url)
            root = "https://api.github.com/repos/example/board/"
            if url == root + "pulls/4":
                return 200, {}, metadata
            self.assertEqual(url, root + f"commits/{metadata['head']['sha']}/check-runs?filter=all&per_page=100")
            return 200, {}, {"check_runs": checks}

        reader = GitHubReader(transport=read)
        for client, key, project, linked in (
            (owner, "T-1", "T", True), (owner, "T-2", "T", False), (other, "COURSE-1", "COURSE", True),
        ):
            fixture.action(client, "create-task", {"title": "CI fixture", "step": "Check the sample.", "project": project})
            if linked:
                fixture.action(client, "link-reference", {"id": key, "label": "GitHub PR", "url": pull})

        def tick():
            with closing(fixture.connect()) as db:
                return refresh(db, reader, configured, board_url=fixtures.ORIGIN + fixtures.BASE)

        def activity(key):
            items = fixture.call(owner, f"/api/v1/tasks/{key}/activity").json["items"]
            return [event for event in items if event["context"].get("github_event") == "ci-job"]

        self.assertEqual(tick(), {"sources": 1, "activity": 4, "deployments": 0, "errors": []})
        self.assertEqual(len(reads), 2)
        self.assertEqual(tick()["activity"], 0)
        self.assertEqual(activity("T-2"), [])
        self.assertEqual(activity("COURSE-1"), [])
        self.assertEqual(fixture.call(owner, "/api/v1/tasks/T-1").json["task"]["state"], "ready")
        outcomes = {event["context"]["conclusion"]: event for event in activity("T-1")}
        self.assertEqual(set(outcomes), {"success", "failure", "cancelled", "skipped"})
        self.assertEqual(outcomes["failure"]["note"], "Database replay failed.")
        self.assertEqual(outcomes["cancelled"]["note"], "Portable checks canceled.")
        self.assertEqual(outcomes["failure"]["context"]["head_sha"], head)
        self.assertIn("https://github.com/example/board/actions/runs/8/job/2",
                      [link["url"] for link in outcomes["failure"]["links"]])

        checks.append(check(8, "success", name="Database replay", completed_at="2026-11-22T10:03:00Z"))
        self.assertEqual(tick()["activity"], 1)
        metadata["head"]["sha"] = next_head
        self.assertEqual(tick()["activity"], 1)
        self.assertEqual(tick()["activity"], 0)
        results = activity("T-1")
        self.assertEqual(len(results), 6)
        self.assertEqual([event["context"]["check_run_id"] for event in results if event["context"]["head_sha"] == next_head], [4])
        notices = "/api/v1/notifications/inbox?scope=all&view=updates"
        self.assertEqual(len(fixture.call(owner, notices).json["items"]), 6)
        self.assertEqual(fixture.call(other, notices).json["items"], [])

    def test_ci_only_records_jobs_without_backfilling_merges(self):
        fixture = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        configured = configuration(json.dumps({
            "T": {"github-events": {"repository": "example/board", "merge": False, "ci_jobs": {}}},
            "COURSE": {"github-events": {"repository": "example/board"}},
        }))
        app = fixture.app(portal_reader=True, project_extensions=configured)
        owner, owner_key = fixture.login(app, "Avery")
        fixture.cli("register-project", "COURSE", "Course", "--dri", owner_key)
        pull = "https://github.com/example/board/pull/4"
        for project in ("T", "COURSE"):
            fixture.action(owner, "create-task", {"title": "Check CI", "step": "Read CI.", "project": project})
            fixture.action(owner, "link-reference", {"id": f"{project}-1", "label": "GitHub PR", "url": pull})
            fixture.action(owner, "advance-task", {
                "id": f"{project}-1", "transition": "start", "note": "Reading CI.",
            })

        head = "a" * 40
        at = "2026-11-22T10:00:00Z"
        requests = []

        def read(request):
            url = request.full_url
            requests.append(url)
            root = "https://api.github.com/repos/example/board/"
            if url == root + "pulls/4":
                return 200, {}, merged_pull(4, at, head={"sha": head})
            if url == root + "issues/4/timeline?per_page=20&page=1":
                return 200, {}, [merged_event("b" * 40, at)]
            self.assertEqual(url, root + f"commits/{head}/check-runs?filter=all&per_page=100")
            return 200, {}, {"check_runs": [{
                "id": 1, "name": "Portable checks", "status": "completed", "conclusion": "success",
                "completed_at": at, "head_sha": head, "app": {"slug": "github-actions"},
                "html_url": "https://github.com/example/board/actions/runs/8/job/1",
            }]}

        with closing(fixture.connect()) as db:
            reader = GitHubReader(transport=read)
            self.assertEqual(refresh(db, reader, configured, board_url=fixtures.ORIGIN + fixtures.BASE),
                             {"sources": 1, "activity": 1, "deployments": 0, "errors": []})
            self.assertEqual(len(requests), 3)
            self.assertEqual(refresh(db, reader, configured, board_url=fixtures.ORIGIN + fixtures.BASE)["activity"], 0)

        for ticket, event_kind in (("T-1", "ci-job"), ("COURSE-1", "pull-merged")):
            events = fixture.call(owner, f"/api/v1/tasks/{ticket}/activity").json["items"]
            self.assertEqual([event["context"]["github_event"] for event in events
                              if "github_event" in event["context"]], [event_kind])
            self.assertEqual(fixture.call(owner, f"/api/v1/tasks/{ticket}").json["task"]["state"], "in_progress")
        self.assertEqual(fixture.call(owner, "/api/v1/notifications/inbox?scope=all&view=updates").json["items"], [])

    def test_ci_reporting_modes(self):
        fixture = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        replay_ci_reporting_modes(self, fixture, fixture.app(portal_reader=True), fixture.connect)

    def test_ci_result_wait_uses_the_reviewed_head_even_after_a_timeout(self):
        self._ci_wait("success", "passed")

    def test_ci_result_wait_returns_failure_once(self):
        self._ci_wait("failure", "failed")

    def test_ci_result_wait_has_a_timed_fallback_without_success_evidence(self):
        self._ci_wait(None, None)

    def test_attached_source_watch_uses_the_same_exact_ci_summary(self):
        self._ci_wait("success", "passed", source_watch=True)

    def _ci_wait(self, conclusion, outcome, *, source_watch=False):
        from tasks_github_extensions import _metadata_sources

        fixture = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        checks = [{"name": name, "app_id": 17} for name in ("Portable checks", "Database replay")]
        config = configuration(json.dumps({"T": {"github-events": {
            "repository": "example/board", "ci_jobs": {"tracked_checks": checks},
        }}}))
        app = fixture.app(portal_reader=True, project_extensions=config)
        owner, owner_id = fixture.login(app, "Avery")
        reviewer, reviewer_id = fixture.login(app, "Blake")
        with closing(fixture.connect()) as db, write(db):
            register(db, "T", "Taskboard", owner_id)
        pull = "https://github.com/example/board/pull/4"
        head = "a" * 40
        start, finish, fallback = ("2030-01-01T10:" + minute + ":00Z" for minute in ("00", "03", "20"))
        target = {"pull": pull, "event": "ci-result", "head_sha": head, "required_checks": checks}
        proposal = {
            "id": "T-1", "attempt_key": "00000000-0000-0000-0000-000000000001", "reviewer": reviewer_id,
            "wait": {"github": target, "note": "Check all required runs.", "recheck_at": fallback,
                     "trigger": {"event": "CI result", "actor": "GitHub", "evidence": "Pinned check runs",
                                 "work_now": "Check other work."}},
        }
        with patch("tasks_core.timestamp", return_value=start):
            fixture.action(owner, "create-task", {"title": "Check CI", "step": "Review checks."})
            fixture.action(owner, "link-reference", {"id": "T-1", "label": "GitHub PR", "url": pull})
            fixture.action(owner, "advance-task", {"id": "T-1", "transition": "start", "note": "Check CI."})
            fixture.action(owner, "propose-wait", proposal, status=409)
            url = "/api/v1/projects/T/watcher-config"
            settings = fixture.call(owner, url).json
            fixture.call(owner, url, method="PUT", json={
                "expected_revision": settings["revision"],
                "settings": {**settings["settings"], "ci_mode": "summary", "pending_threshold_seconds": 60},
            })
            for invalid, status in (({"head_sha": "short"}, 400), ({"required_checks": checks[:1]}, 409)):
                fixture.action(owner, "propose-wait", {
                    **proposal, "wait": {**proposal["wait"], "github": {**target, **invalid}},
                }, status=status)
            if source_watch:
                saved = fixture.action(owner, "link-reference", {
                    "id": "T-1", "label": "GitHub PR", "url": pull,
                    "watch": {"event": "ci-result", "head_sha": head},
                })["source_watch"]
                del proposal["wait"]["github"]
                proposal["wait"]["source_watch"] = {"url": pull, "generation": saved["generation"]}
            attempt = fixture.action(owner, "propose-wait", proposal)["attempt_id"]
            fixture.action(reviewer, "record-wait-verdict", {
                "id": "T-1", "attempt_id": attempt, "verdict": "pass", "note": "Verified.", "url": pull,
            })
            fixture.action(owner, "advance-task", {
                "id": "T-1", "transition": "wait", "wait_attempt_id": attempt, "note": proposal["wait"]["note"],
            })

        def current():
            return fixture.action(owner, "task", query_string={"id": "T-1"})["task"]

        def poll(jobs, *, sha=head, total=None, state="open", rules=config):
            def read(request):
                if request.full_url.endswith("/pulls/4"):
                    return 200, {}, {"state": state, "head": {"sha": sha}, "merged": False}
                return 200, {}, {"total_count": total or len(jobs), "check_runs": [dict(j, head_sha=sha) for j in jobs]}
            with patch("tasks_core.timestamp", return_value=finish), closing(fixture.connect()) as db:
                refresh(db, GitHubReader(transport=read), rules, board_url=fixtures.ORIGIN + fixtures.BASE)
            return current()

        first = {"id": 1, "name": checks[0]["name"], "app": {"id": 17, "slug": "github-actions"},
                 "status": "completed", "conclusion": "success", "started_at": start, "completed_at": finish}
        second = dict(first, id=2, name=checks[1]["name"])
        both = [first, second]
        changed = configuration(json.dumps({"T": {"github-events": {
            "repository": "example/board", "ci_jobs": {"tracked_checks": checks[:1]},
        }}}))
        waiting = current()
        self.assertEqual(waiting["reminder"]["at"], fallback)
        for jobs, options in [
            ([first, dict(second, status="in_progress", conclusion=None)], {}),
            (both, {"sha": "b" * 40}), (both, {"total": 3}), (both, {"state": "closed"}),
            ([first], {}), (both, {"rules": changed}), ([first, dict(second, app={"id": 18})], {}),
            ([*both, dict(second, id=3, conclusion="failure")], {}),
            ([dict(job, completed_at=start) for job in both], {}),
        ]:
            self.assertEqual(poll(jobs, **options)["event_id"], waiting["event_id"])
        activity = fixture.call(owner, "/api/v1/tasks/T-1/activity").json["items"]
        self.assertEqual([event["context"]["conclusion"] for event in activity
                          if event["context"].get("github_event") == "ci-summary"
                          and event["context"]["head_sha"] == head], ["pending_overdue"])
        fixture.action(owner, "create-task", {"title": "Other PR", "step": "Check the next source."})
        fixture.action(owner, "link-reference", {"id": "T-2", "label": "Other", "url": pull[:-1] + "5"})
        with closing(fixture.connect()) as db:
            self.assertEqual(_metadata_sources(db, config, limit=1)[0]["target"], pull)
        if outcome:
            # The current attempt is unambiguous now. A prior timeout report must not suppress it.
            result = poll([first, dict(second, id=3, conclusion=conclusion)])
            self.assertEqual((result["state"], result["dri"]), ("ready", owner_id))
            proof = result["context"]["verified_github_wait"]
            self.assertEqual(proof["conclusion"], outcome)
            self.assertEqual({run["run_id"] for run in proof["runs"]}, {1, 3})
            self.assertEqual(poll(both)["event_id"], result["event_id"])
        else:
            fixture.cli("recurring-tick", "--as-of", fallback)
            result = current()
            self.assertEqual(result["state"], "ready")
            self.assertTrue(result["context"]["wait_recheck"])
            self.assertEqual(poll(both)["event_id"], result["event_id"])

    def test_summary_preserves_the_reviewed_next_event_wake_before_reporting(self):
        fixture = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        tracked = [{"name": name, "app_id": 17} for name in ("Portable checks", "Database replay")]
        configured = configuration(json.dumps({"T": {"github-events": {
            "repository": "example/board", "ci_jobs": {"tracked_checks": tracked},
        }}}))
        app = fixture.app(portal_reader=True, project_extensions=configured)
        owner, owner_id = fixture.login(app, "Avery")
        reviewer, reviewer_id = fixture.login(app, "Blake")
        with closing(fixture.connect()) as db, write(db):
            register(db, "T", "Taskboard", owner_id)
        pull = "https://github.com/example/board/pull/4"
        pending_at = "2030-01-01T10:00:00Z"
        completed_at = "2030-01-01T10:01:00Z"
        head = "a" * 40
        with patch("tasks_core.timestamp", return_value=pending_at):
            fixture.action(owner, "create-task", {"title": "Track CI", "step": "Check the provider."})
            fixture.action(owner, "link-reference", {"id": "T-1", "label": "GitHub PR", "url": pull})
            fixture.action(owner, "advance-task", {"id": "T-1", "transition": "start", "note": "Check CI."})
            first = fixture.action(owner, "propose-wait", {
                "id": "T-1", "attempt_key": "00000000-0000-0000-0000-000000000001", "reviewer": reviewer_id,
                "wait": {"github": {"pull": pull, "event": "next-event"}, "note": "Wait for a real provider event.",
                         "trigger": {"event": "GitHub completes a check.", "actor": "GitHub",
                                     "evidence": "Exact check run.", "work_now": "Keep checking fixtures."}},
            })["attempt_id"]
            fixture.action(reviewer, "record-wait-verdict", {
                "id": "T-1", "attempt_id": first, "verdict": "pass", "note": "Verified.", "url": pull,
            })
            fixture.action(owner, "advance-task", {
                "id": "T-1", "transition": "wait", "wait_attempt_id": first, "note": "Wait for a real provider event.",
            })
            settings_url = "/api/v1/projects/T/watcher-config"
            settings = fixture.call(owner, settings_url).json
            fixture.call(owner, settings_url, method="PUT", json={
                "expected_revision": settings["revision"], "settings": {**settings["settings"], "ci_mode": "summary"},
            })

        def read(request):
            if request.full_url.endswith("/pulls/4"):
                return 200, {}, {"state": "open", "head": {"sha": head}}
            jobs = [
                {"id": 1, "name": "Portable checks", "head_sha": head, "app": {"id": 17, "slug": "github-actions"},
                 "status": "completed", "conclusion": "success", "completed_at": completed_at},
                {"id": 2, "name": "Database replay", "head_sha": head, "app": {"id": 17, "slug": "github-actions"},
                 "status": "in_progress", "conclusion": None, "started_at": pending_at},
            ]
            return 200, {}, {"total_count": len(jobs), "check_runs": jobs}

        with patch("tasks_core.timestamp", return_value=completed_at), closing(fixture.connect()) as db:
            result = refresh(db, GitHubReader(transport=read), configured, board_url=fixtures.ORIGIN + fixtures.BASE)
        self.assertEqual((result["activity"], result["errors"]), (0, []))
        task = fixture.action(owner, "task", query_string={"id": "T-1"})["task"]
        self.assertEqual((task["state"], task["dri"]), ("ready", owner_id))
        proof = task["context"]["verified_github_wait"]
        self.assertEqual((proof["event"], proof["provider_receipt"], proof["provider_at"]),
                         ("ci-job", f"github:ci-job:1:{completed_at}", completed_at))



class GitHubCISettingsTest(unittest.TestCase):
    def test_ci_job_rule_does_not_allow_automatic_completion(self):
        with self.assertRaisesRegex(ValueError, "Set only notify_dri"):
            configuration('{"T":{"github-events":{"repository":"example/board","ci_jobs":{"complete":true}}}}')


def replay_ci_reporting_modes(test, fixture, app, open_board):
    from urllib.parse import parse_qs, urlsplit

    from taskboard_server.watcher_config import DEFAULTS
    from tasks_extensions import ensure_schema
    from tasks_github_webhooks import enqueue, pending

    owner, owner_id = fixture.login(app, "Avery")
    with closing(open_board()) as db, write(db):
        register(db, "T", "Taskboard", owner_id)
        register(db, "LAB", "Separate Board", owner_id)
    pull = "https://github.com/example/board/pull/4"
    for project in ("T", "LAB"):
        fixture.action(owner, "create-task", {"title": "Check fictional CI", "step": "Inspect the check.", "project": project})
        fixture.action(owner, "link-reference", {"id": f"{project}-1", "label": "GitHub PR", "url": pull})
    tracked = [{"name": f"Matrix {number}", "app_id": 17} for number in range(1, 114)]
    configured = configuration(json.dumps({"T": {"github-events": {
        "repository": "example/board", "merge": False, "ci_jobs": {"tracked_checks": tracked},
    }}}))
    head, next_head = "a" * 40, "b" * 40
    at = "2030-01-01T10:00:00Z"

    def check(number, *, status="completed", conclusion="success"):
        return {"id": number, "name": f"Matrix {number}", "app": {"id": 17, "slug": "github-actions"},
                "status": status, "conclusion": conclusion, "completed_at": at, "head_sha": head}

    jobs = [{**check(900), "completed_at": "2030-01-01T09:57:00Z"}]
    reads = []
    missing = False

    def transport(request):
        url = urlsplit(request.full_url)
        if url.path.endswith("/pulls/4"):
            reads.append("pull")
            return 200, {}, {"state": "open", "head": {"sha": head}}
        test.assertEqual(url.path, f"/repos/example/board/commits/{head}/check-runs")
        page = int(parse_qs(url.query).get("page", ["1"])[0])
        reads.append(page)
        if page == 2 and missing:
            return 404, {}, None
        headers = {"Link": '<https://api.github.com/unused>; rel="next"'} if page == 1 and len(jobs) > 100 else {}
        return 200, headers, {"total_count": len(jobs), "check_runs": jobs[(page - 1) * 100:page * 100]}

    def save(revision, **settings):
        return fixture.call(owner, "/api/v1/projects/T/watcher-config", method="PUT", json={
            "expected_revision": revision, "settings": {**DEFAULTS, **settings},
        }).json["revision"]

    def tick(second, expected_reads, require_reads=None):
        reads.clear()
        with patch("tasks_core.timestamp", return_value=second), closing(open_board()) as db:
            result = refresh(db, GitHubReader(transport=transport), configured, board_url=fixtures.ORIGIN + fixtures.BASE,
                             require_reads=require_reads)
        test.assertEqual(reads, expected_reads)
        return result

    def activity(ticket):
        events = fixture.call(owner, f"/api/v1/tasks/{ticket}/activity", query_string={"limit": 100}).json["items"]
        return [event for event in events
                if event["context"].get("github_event", "").startswith("ci-")]

    # The API predecessor has all extension tables except this one. A new
    # worker can tick against that ledger before the new app starts.
    with closing(open_board()) as db, write(db):
        db.execute("DROP TABLE github_ci_evidence")
    test.assertEqual(tick("2030-01-01T09:58:00Z", ["pull", 1])["activity"], 1)
    test.assertEqual(tick("2030-01-01T09:59:00Z", ["pull", 1])["activity"], 0)
    with closing(open_board()) as db, write(db):
        ensure_schema(db)
    old_job, = activity("T-1")
    test.assertEqual(old_job["context"]["check_run_id"], 900)

    jobs = [check(1), check(2)]
    revision = save(0, batch_window_seconds=60)
    test.assertEqual(tick(at, ["pull", 1])["activity"], 0)
    test.assertEqual(tick("2030-01-01T10:00:59Z", ["pull", 1])["activity"], 0)
    test.assertEqual(tick("2030-01-01T10:01:00Z", ["pull", 1])["activity"], 1)
    batch, recorded_job = activity("T-1")
    test.assertEqual(recorded_job["id"], old_job["id"])
    test.assertEqual(batch["context"]["github_event"], "ci-batch")
    test.assertEqual([job["context"]["check_run_id"] for job in batch["context"]["ci_receipts"]], [1, 2])
    test.assertEqual([job["at"] for job in batch["context"]["ci_receipts"]], [at, at])
    test.assertEqual(tick("2030-01-01T10:02:00Z", ["pull", 1])["activity"], 0)

    save(revision, ci_mode="summary", pending_threshold_seconds=60)
    jobs = [check(number) for number in range(1, 114)]
    jobs[-1]["conclusion"] = "failure"
    missing = True
    test.assertEqual(tick("2030-01-01T10:03:00Z", ["pull", 1, 2])["activity"], 0)
    missing = False
    jobs[-2].update(status="in_progress", conclusion=None, completed_at=None)
    test.assertEqual(tick("2030-01-01T10:03:15Z", ["pull", 1, 2])["activity"], 0)
    jobs[-2].update(status="completed", conclusion="success", completed_at="2030-01-01T10:03:30Z")
    test.assertEqual(tick("2030-01-01T10:03:30Z", ["pull", 1, 2])["activity"], 1)
    test.assertEqual(activity("T-1")[0]["context"]["conclusion"], "failed")
    test.assertEqual(tick("2030-01-01T10:05:00Z", ["pull", 1, 2])["activity"], 0)

    newer = {**jobs[-1], "id": 114, "conclusion": "success"}
    jobs.append(newer)
    test.assertEqual(tick("2030-01-01T10:06:00Z", ["pull", 1, 2])["activity"], 0)
    jobs.pop(-2)
    test.assertEqual(tick("2030-01-01T10:07:00Z", ["pull", 1, 2])["activity"], 0)
    test.assertEqual(activity("T-1")[0]["context"]["conclusion"], "failed")

    head = next_head
    jobs = [{**check(number), "id": number + 200} for number in range(1, 114)]
    jobs[-1].update(status="in_progress", conclusion=None, completed_at=None)
    jobs[-2]["conclusion"] = "failure"
    test.assertEqual(tick("2030-01-01T10:08:00Z", ["pull", 1, 2])["activity"], 0)
    test.assertEqual(tick("2030-01-01T10:08:59Z", ["pull", 1, 2])["activity"], 0)
    test.assertEqual(tick("2030-01-01T10:09:00Z", ["pull", 1, 2])["activity"], 1)
    timeout = activity("T-1")[0]
    latest = timeout["context"]
    test.assertEqual((latest["head_sha"], latest["conclusion"]), (next_head, "pending_overdue"))
    for status in ("Matrix 111 — success", "Matrix 112 — failure", "Matrix 113 — in_progress"):
        test.assertIn(status, timeout["details"])
    test.assertEqual(tick("2030-01-01T10:10:00Z", ["pull", 1, 2])["activity"], 0)
    test.assertEqual(activity("LAB-1"), [])

    configured.update(configuration(json.dumps({"LAB": {"github-events": {
        "repository": "example/board", "merge": False, "ci_jobs": {},
    }}})))
    reservations = []

    def limit_reads(count):
        reservations.append(count)
        if len(reservations) > 1:
            raise RefreshDeferred("deploy_headroom", "2030-01-01T10:20:00Z")

    delivery = "00000000-0000-0000-0000-000000000001"
    with closing(open_board()) as db:
        test.assertEqual(enqueue(db, "T", delivery, pull, exact=True, timestamp=at), 1)
    limited = tick("2030-01-01T10:11:00Z", ["pull", 1], require_reads=limit_reads)
    test.assertEqual(reservations, [2, 1])
    test.assertEqual(limited["deferred"], {"reason": "deploy_headroom", "retry_at": "2030-01-01T10:20:00Z"})
    test.assertEqual(limited["activity"], 100)
    test.assertEqual(len(activity("LAB-1")), 100)
    test.assertEqual(activity("T-1")[0]["context"]["conclusion"], "pending_overdue")
    with closing(open_board()) as db:
        test.assertEqual([cue["delivery"] for cue in pending(db, 10)], [delivery])
    jobs[-1].update(status="completed", conclusion="success", completed_at="2030-01-01T10:15:00Z")
    test.assertEqual(tick("2030-01-01T10:20:00Z", ["pull", 1, 2])["activity"], 0)
    test.assertEqual(activity("T-1")[0]["id"], timeout["id"])
    with closing(open_board()) as db:
        test.assertEqual(list(pending(db, 10)), [])
        receipts = {row["observation"] for row in db.execute(
            "SELECT observation FROM extension_deliveries WHERE observation LIKE 'ci-summary:%'"
        )}
        test.assertEqual(receipts, {f"ci-summary:{revision}{suffix}"
                                   for revision in ("a" * 40, next_head)
                                   for suffix in ("", ":passed", ":failed", ":pending_overdue")})
        evidence = db.execute(
            "SELECT evidence FROM github_ci_evidence WHERE receipt_key = ?",
            ("github:ci-job:313:2030-01-01T10:15:00Z",),
        ).fetchone()
        test.assertEqual(json.loads(evidence["evidence"])["context"]["conclusion"], "success")
