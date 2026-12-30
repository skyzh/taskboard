"""Verify the optional qualification path using public REST response fixtures."""

from copy import deepcopy
import json
import unittest
from urllib.error import HTTPError

from github_main import GitHubRateLimited
from hosted_compatibility import NOTICE, PORTABLE, QUALIFICATION, STEP, WORKFLOW, public_compatibility_proof


REPO = "fixture/taskboard"
AFTER = "a" * 40
BEFORE = "b" * 40
APP, RUN, ATTEMPT, PORTABLE_JOB, QUALIFICATION_JOB = 31, 32, 2, 33, 34


def qualify_run(responses, run, portable, before):
    """Supply public REST fixtures for one qualifying main-push attempt."""
    root = "/repos/" + run["head_repository"]["full_name"]
    run.update(path=WORKFLOW, run_attempt=1, repository=run["head_repository"], conclusion="success")
    commit = run["head_sha"]
    job_id = portable["id"] + 1000
    head = dict(head_sha=commit, status="completed", conclusion="success")
    job = dict(head, run_id=run["id"], run_attempt=1, head_branch="main")
    url = f"{root}/check-runs/{job_id}"
    step = dict(name=STEP, status="completed", conclusion="success")
    qualification = dict(job, id=job_id, name=QUALIFICATION, steps=[step], check_run_url="https://api.github.com" + url)
    responses[f"{root}/actions/jobs/{portable['id']}"] = dict(
        job, id=portable["id"], name=PORTABLE, check_run_url=f"https://api.github.com{root}/check-runs/{portable['id']}")
    responses[f"{root}/actions/runs/{run['id']}/attempts/1/jobs?per_page=100"] = {
        "jobs": [qualification], "total_count": 1,
    }
    responses[url] = dict(head, id=job_id, name=QUALIFICATION, app=portable["app"], check_suite=portable["check_suite"])
    candidate, base = "c" * 64, "d" * 64
    proof = {
        "schema": "taskboard-public-compatibility/v1", "status": "pass", "candidate": candidate, "base": base,
        "pairings": [
            {"client": candidate, "server": base, "roles": ["candidate"], "workflow": "start-wait-resume",
             "unavailable_action": "no-new-cli-action-selected"},
            {"client": base, "server": candidate, "roles": ["predecessor"], "workflow": "start-wait-resume",
             "default_scope": "all"},
        ],
        "browser": {"client": base, "server": candidate, "task": "T-2", "rendered": True},
    }
    notice = dict(title=NOTICE, annotation_level="notice", message=json.dumps(dict(before=before, after=commit, proof=proof)))
    responses[url + "/annotations?per_page=100"] = [notice]
    return qualification, notice


class QualificationProvenanceTest(unittest.TestCase):
    def setUp(self):
        root = f"/repos/{REPO}"
        self.gate = {"repo": REPO, "commit": AFTER, "checks": {PORTABLE: {"run_id": PORTABLE_JOB, "app_id": APP}}}
        self.portable = f"{root}/actions/jobs/{PORTABLE_JOB}"
        self.run = f"{root}/actions/runs/{RUN}"
        self.jobs = f"{self.run}/attempts/{ATTEMPT}/jobs?per_page=100"
        self.check = f"{root}/check-runs/{QUALIFICATION_JOB}"
        self.annotations = f"{self.check}/annotations?per_page=100"
        self.proof = {"schema": "taskboard-public-compatibility/v1", "status": "pass",
                      "candidate": "c" * 64, "base": "d" * 64}
        self.envelope = {"after": AFTER, "before": BEFORE, "proof": self.proof}
        self.notice = {"title": NOTICE, "annotation_level": "notice", "message": json.dumps(self.envelope)}
        head = {"head_sha": AFTER, "status": "completed", "conclusion": "success"}
        job = {**head, "run_id": RUN, "run_attempt": ATTEMPT, "head_branch": "main"}
        portable = {**job, "id": PORTABLE_JOB, "name": PORTABLE,
                    "check_run_url": f"https://api.github.com{root}/check-runs/{PORTABLE_JOB}"}
        qualification = {**job, "id": QUALIFICATION_JOB, "name": QUALIFICATION,
                         "check_run_url": f"https://api.github.com{self.check}",
                         "steps": [{"name": STEP, "status": "completed", "conclusion": "success"}]}
        self.responses = {
            self.portable: portable,
            self.run: {**head, "id": RUN, "run_attempt": ATTEMPT, "event": "push", "head_branch": "main",
                       "path": WORKFLOW, "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO}},
            self.jobs: {"jobs": [portable, qualification], "total_count": 2},
            self.check: {**head, "id": QUALIFICATION_JOB, "name": QUALIFICATION, "app": {"id": APP}},
            self.annotations: [self.notice],
        }

    def prove(self, read=None, *, predecessor=BEFORE):
        return public_compatibility_proof({"repo": REPO}, self.gate, read or self.responses.__getitem__,
                                          predecessor_commit=predecessor)

    def test_returns_one_notice_from_sibling_job_on_exact_protected_attempt(self):
        requests = []

        def read(path):
            requests.append(path)
            return self.responses[path]

        self.assertEqual(self.prove(read), self.proof)
        self.assertEqual(requests, [self.portable, self.run, self.jobs, self.check, self.annotations])

    def test_mismatched_required_job_workflow_and_optional_check_metadata_fall_back(self):
        for endpoint, field, value in (
            (self.portable, "id", PORTABLE_JOB + 1),
            (self.portable, "name", QUALIFICATION),
            (self.portable, "head_sha", BEFORE),
            (self.portable, "check_run_url", "https://api.github.com/repos/elsewhere/fixture/check-runs/33"),
            (self.run, "event", "pull_request"),
            (self.run, "head_branch", "fixture"),
            (self.run, "head_repository", {"full_name": "fixture/fork"}),
            (self.run, "repository", {"full_name": "fixture/fork"}),
            (self.run, "path", ".github/workflows/sre38-arm64.yml"),
            (self.run, "run_attempt", ATTEMPT + 1),
            (self.run, "status", "in_progress"),
            (self.run, "conclusion", "failure"),
            (self.check, "id", PORTABLE_JOB),
            (self.check, "app", {"id": APP + 1}),
            (self.check, "head_sha", BEFORE),
            (self.check, "conclusion", "failure"),
        ):
            with self.subTest(endpoint=endpoint, field=field, value=value):
                responses = deepcopy(self.responses)
                responses[endpoint][field] = value
                self.assertIsNone(self.prove(responses.__getitem__))

    def test_only_one_successful_qualification_job_and_step_are_eligible(self):
        qualification = self.responses[self.jobs]["jobs"][1]
        cases = (
            [], [qualification, qualification],
            [{**qualification, "run_id": RUN + 1}],
            [{**qualification, "run_attempt": ATTEMPT - 1}],
            [{**qualification, "head_branch": "fixture"}],
            [{**qualification, "check_run_url": self.responses[self.portable]["check_run_url"]}],
            [{**qualification, "status": "in_progress"}],
            [{**qualification, "conclusion": "cancelled"}],
            [{**qualification, "steps": []}],
            [{**qualification, "steps": qualification["steps"] * 2}],
            [{**qualification, "steps": [{**qualification["steps"][0], "conclusion": "failure"}]}],
            [{**qualification, "steps": [{**qualification["steps"][0], "conclusion": "skipped"}]}],
        )
        for jobs in cases:
            with self.subTest(jobs=jobs):
                rows = [self.responses[self.portable], *jobs]
                responses = {**self.responses, self.jobs: {"jobs": rows, "total_count": len(rows)}}
                self.assertIsNone(self.prove(responses.__getitem__))
        incomplete = {**self.responses[self.jobs], "total_count": 3}
        self.assertIsNone(self.prove({**self.responses, self.jobs: incomplete}.__getitem__))

    def test_notice_requires_exact_commit_pair_and_a_single_bounded_object(self):
        for predecessor in (None, "abc", "e" * 40):
            with self.subTest(predecessor=predecessor):
                self.assertIsNone(self.prove(predecessor=predecessor))
        for annotations in (
            [], [self.notice] * 2, [self.notice] * 100,
            [{**self.notice, "annotation_level": "warning"}],
            [{**self.notice, "message": "{"}],
            [{**self.notice, "message": " " * 8192 + "{}"}],
            [{**self.notice, "message": json.dumps({**self.envelope, "after": BEFORE})}],
            [{**self.notice, "message": json.dumps({**self.envelope, "proof": []})}],
        ):
            with self.subTest(size=len(annotations)):
                self.assertIsNone(self.prove({**self.responses, self.annotations: annotations}.__getitem__))

    def test_missing_or_forbidden_metadata_falls_back_and_rate_limit_propagates(self):
        for status in (403, 404):
            def read(path):
                if path == self.annotations:
                    error = HTTPError(path, status, "fictional response", {}, None)
                    error.close()
                    raise error
                return self.responses[path]

            self.assertIsNone(self.prove(read))

        def limited(_):
            raise GitHubRateLimited(42)

        with self.assertRaises(GitHubRateLimited) as raised:
            self.prove(limited)
        self.assertEqual(raised.exception.retry_at, 42)


class CarriedQualificationTest(unittest.TestCase):
    # The two successful failed-jobs-only retries in SRE-535. Both endpoints
    # returned HTTP 200 with [], not a missing or inaccessible resource.
    cases = (
        (52766040303, 163318555261, 163359779570, "14:05:18", "14:06:44", "15:13:01"),
        (52783495385, 163378159939, 163488993947, "15:42:48", "15:44:29", "18:43:27"),
    )

    def fixture(self, case):
        run_id, original, retry, start, end, rerun = case
        root = "/repos/" + REPO
        self.settings = {"repo": REPO, "required_checks": {PORTABLE: APP}}
        self.responses = {}
        self.run = dict(id=run_id, head_repository=dict(full_name=REPO), head_sha=AFTER, head_branch="main",
                        event="push", status="completed", check_suite_id=71, workflow_id=72)
        portable = dict(id=PORTABLE_JOB, name=PORTABLE, app=dict(id=APP), check_suite=dict(id=71),
                        head_sha=AFTER, status="completed", conclusion="success")
        self.responses[root + "/actions/workflows/ci.yml/runs?branch=main&event=push&per_page=100"] = {
            "workflow_runs": [self.run]}
        self.responses[f"{root}/commits/{AFTER}/check-runs?filter=latest&per_page=100"] = {
            "total_count": 1, "check_runs": [portable]}
        job, self.notice = qualify_run(self.responses, self.run, portable, BEFORE)
        path = f"{root}/actions/runs/{run_id}"
        self.previous = dict(self.run, conclusion="failure", run_started_at="2026-12-30T14:00:00Z")
        self.responses[path + "/attempts/1"] = self.previous
        self.run.update(run_attempt=2, run_started_at=f"2026-12-30T{rerun}Z")
        self.responses[f"{root}/actions/jobs/{PORTABLE_JOB}"]["run_attempt"] = 2
        self.old_url = f"{root}/check-runs/{original}"
        self.new_url = f"{root}/check-runs/{retry}"
        job.update(id=original, check_run_url="https://api.github.com" + self.old_url, runner_id=73,
                   started_at=f"2026-12-30T{start}Z", completed_at=f"2026-12-30T{end}Z")
        job["steps"][0].update(started_at=job["started_at"], completed_at=job["completed_at"])
        self.original = job
        self.retry = dict(deepcopy(job), id=retry, run_attempt=2, check_run_url="https://api.github.com" + self.new_url)
        self.responses[path + "/attempts/2/jobs?per_page=100"] = {"jobs": [self.retry], "total_count": 1}
        for url, row, annotations in ((self.old_url, job, [self.notice]), (self.new_url, self.retry, [])):
            self.responses[url] = dict(portable, id=row["id"], name=QUALIFICATION,
                                       output=dict(annotations_count=len(annotations)))
            self.responses[url + "/annotations?per_page=100"] = annotations

    def select(self):
        from github_main import newest_checked_commit
        return newest_checked_commit(self.settings, [AFTER], self.responses.__getitem__)

    def test_both_successful_retries_retain_latest_gate_and_original_notice_source(self):
        for case in self.cases:
            with self.subTest(run=case[0]):
                self.fixture(case)
                gate = self.select()
                self.assertIsNotNone(gate)
                self.assertEqual(gate["workflow_run_id"], case[0])
                evidence = gate["public_qualification"]
                self.assertEqual((evidence["job_id"], evidence["run_attempt"]), (case[2], 2))
                self.assertEqual(evidence["notice_source"], {"job_id": case[1], "run_attempt": 1})
                self.assertEqual(evidence["before"], BEFORE)

    def test_no_fallback_for_fresh_or_conflicting_evidence(self):
        for field, value in (
            ("id", 41), ("workflow_id", 80), ("path", "other"), ("head_sha", BEFORE),
            ("check_suite_id", 82), ("event", "workflow_dispatch"), ("run_attempt", 2),
            ("head_repository", {"full_name": "other/repo"}), ("head_branch", "other"),
            ("status", "in_progress"), ("run_started_at", "2026-12-30T14:06:00Z"),
        ):
            with self.subTest(field=field):
                self.fixture(self.cases[0])
                self.previous[field] = value
                self.assertIsNone(self.select())
        for change in (
            lambda: self.run.update(conclusion="failure"),
            lambda: self.run.update(run_started_at=self.retry["started_at"]),
            lambda: self.retry.update(runner_id=75),
            lambda: self.original.update(conclusion="failure"),
            lambda: self.original.update(completed_at=self.original["started_at"]),
            lambda: self.original["steps"][0].update(started_at="2026-12-30T14:05:19Z"),
            lambda: self.responses[self.old_url].update(check_suite={"id": 81}),
            lambda: self.responses[self.new_url]["output"].update(annotations_count=1),
            lambda: self.responses[self.old_url + "/annotations?per_page=100"].clear(),
            lambda: self.responses[self.old_url + "/annotations?per_page=100"].append(self.notice),
            lambda: self.responses[self.new_url + "/annotations?per_page=100"].append({"title": "other"}),
            lambda: self.responses[self.new_url + "/annotations?per_page=100"].append(dict(self.notice, message="{")),
            lambda: self.notice.update(message=self.notice["message"].replace(AFTER, BEFORE)),
        ):
            with self.subTest(line=change.__code__.co_firstlineno):
                self.fixture(self.cases[0])
                change()
                self.assertIsNone(self.select())

    def test_second_copy_requires_unbroken_history(self):
        self.fixture(self.cases[0])
        path = f"/repos/{REPO}/actions/runs/{self.run['id']}"
        self.responses[path + "/attempts/2"] = dict(self.run, conclusion="failure")
        self.run.update(run_attempt=3, run_started_at="2026-12-30T16:00:00Z")
        self.responses[f"/repos/{REPO}/actions/jobs/{PORTABLE_JOB}"]["run_attempt"] = 3
        url = f"/repos/{REPO}/check-runs/88"
        copy = dict(self.retry, id=88, run_attempt=3, check_run_url="https://api.github.com" + url)
        self.responses[path + "/attempts/3/jobs?per_page=100"] = {"jobs": [copy], "total_count": 1}
        self.responses[url] = dict(self.responses[self.new_url], id=88)
        self.responses[url + "/annotations?per_page=100"] = []
        self.assertEqual(self.select()["public_qualification"]["notice_source"]["run_attempt"], 1)
        self.retry["runner_id"] += 1
        self.assertIsNone(self.select())
