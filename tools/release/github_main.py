"""Read exact protected main and required check results from public GitHub."""

from datetime import datetime
import fcntl
import json
import re
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from queue_provenance import GIT_COMMIT
from release_plan import ReleaseRejected, write_json
from tasks_github_auth import shared_github_rest_budget


class GitHubRateLimited(OSError):
    def __init__(self, retry_at):
        self.retry_at = retry_at
        super().__init__(f"GitHub REST is rate limited until {retry_at} UTC epoch seconds.")


class RequiredChecksNotReady(ReleaseRejected):
    """An exact commit lacks successful results for its required checks."""

    def __init__(self, message, *, pending=False):
        super().__init__(message)
        self.pending = pending


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def rate_limit_deadline(headers, now):
    retry_after = headers.get("Retry-After", "").strip()
    reset = headers.get("X-RateLimit-Reset", "").strip()
    deadline = now
    if retry_after.isascii() and retry_after.isdigit():
        deadline = now + int(retry_after)
    if headers.get("X-RateLimit-Remaining") == "0" and reset.isascii() and reset.isdigit():
        deadline = max(deadline, int(reset))
    return deadline if deadline > now else None


def read_github(path, *, token=None, connection=None):
    request = Request("https://api.github.com" + path, headers={
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    open_request = urlopen
    budget = shared_github_rest_budget(connection=connection)
    if budget is not None:
        budget.reserve("deploy", authenticated=token is not None)
    if token is not None:
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    if token is not None or budget is not None:
        open_request = build_opener(_NoRedirect()).open
    try:
        with open_request(request, timeout=15) as response:
            return json.load(response)
    except HTTPError as error:
        error.close()
        if error.code in (403, 429) and (deadline := rate_limit_deadline(error.headers, time.time())):
            raise GitHubRateLimited(deadline) from error
        raise


def respect_rate_limit(read, path, *, persist=True):
    """Share one REST retry deadline between the deploy and CI runners."""
    def check_and_read(endpoint):
        if path.is_file():
            retry_at = json.loads(path.read_text(encoding="utf-8"))["retry_at"]
            if time.time() < retry_at:
                raise GitHubRateLimited(retry_at)
        try:
            return read(endpoint)
        except GitHubRateLimited as error:
            if persist:
                write_json(path, {"retry_at": error.retry_at})
            raise

    def guarded_read(endpoint):
        if not persist:
            return check_and_read(endpoint)
        # Serialize one REST request and its deadline, never a build or an intake write.
        with path.with_suffix(".lock").open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return check_and_read(endpoint)

    return guarded_read


def read_github_pages(path, *, field, read):
    """Read CI runs or jobs in 100-item pages using the public REST transport."""
    first = read(path)
    total = first["total_count"]
    if type(total) is not int or not 0 <= total <= 1000:
        raise ValueError("GitHub result exceeds the supported 1,000-item window.")
    pages = [first]
    for offset in range(100, total, 100):
        if len(pages[-1][field]) != 100:
            raise ValueError("GitHub returned a short intermediate page.")
        page = read(f"{path}&page={offset // 100 + 1}")
        if page["total_count"] != total:
            raise ValueError("GitHub changed the result count while it was being read.")
        pages.append(page)
    return pages


def repository_path(settings):
    repo = settings["repo"]
    if not isinstance(repo, str) or re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", repo) is None:
        raise ValueError("Set github.repo to the reviewed public GitHub owner/repository.")
    return f"/repos/{repo}"


def protected_tip(settings, read):
    branch = read(repository_path(settings) + "/branches/main")
    commit = branch["commit"]["sha"]
    if branch["name"] != "main" or branch["protected"] is not True or GIT_COMMIT.fullmatch(commit) is None:
        raise ReleaseRejected("GitHub did not report a protected main tip.")
    return commit


def require_protected_tip(settings, commit, read):
    if protected_tip(settings, read) != commit:
        raise ReleaseRejected("The requested commit must be the exact protected GitHub main tip.")


def required_check_evidence(settings, commit, read, *, suite=None):
    required = settings["required_checks"]
    if not isinstance(required, dict) or not required or any(
        not name or type(app_id) is not int or app_id <= 0 for name, app_id in required.items()
    ):
        raise ValueError("Configure the observed required check names and their GitHub App IDs.")
    repo = repository_path(settings)
    page = read(f"{repo}/commits/{commit}/check-runs?filter=latest&per_page=100")
    if page["total_count"] != len(page["check_runs"]):
        raise ReleaseRejected("GitHub did not return all check results for this commit.")
    checks, pending = {}, None
    for name, app_id in required.items():
        matches = [run for run in page["check_runs"]
                   if (run["name"], (run.get("app") or {}).get("id")) == (name, app_id)
                   and (suite is None or (run.get("check_suite") or {}).get("id") == suite)]
        message = f"Required check {name!r} needs a successful result on {commit}."
        if not matches or (len(matches) == 1 and matches[0]["head_sha"] == commit
                           and matches[0]["status"] in {"queued", "in_progress", "pending", "requested", "waiting"}
                           and matches[0]["conclusion"] is None):
            pending = pending or message
            continue
        if len(matches) != 1 or (
            matches[0]["head_sha"], matches[0]["status"], matches[0]["conclusion"]
        ) != (commit, "completed", "success"):
            raise RequiredChecksNotReady(message)
        run = matches[0]
        checks[name] = {"app_id": app_id, "run_id": run["id"]}
        completed_at = run.get("completed_at")
        if isinstance(completed_at, str):
            try:
                completed = datetime.fromisoformat(completed_at)
            except ValueError:
                pass
            else:
                if completed.utcoffset() is not None:
                    checks[name]["completed_at"] = completed_at
    if pending:
        raise RequiredChecksNotReady(pending, pending=True)
    return {"repo": settings["repo"], "commit": commit, "checks": checks}


def verify_branch_policy(settings, read, *, strict):
    rules = read(repository_path(settings) + "/rules/branches/main")
    policies = [rule["parameters"] for rule in rules if rule["type"] == "required_status_checks"]
    observed = {(check["context"], check.get("integration_id"))
                for policy in policies for check in policy["required_status_checks"]}
    if (observed != set(settings["required_checks"].items())
            or (strict and not any(policy["strict_required_status_checks_policy"] is True for policy in policies))
            or not any(rule["type"] == "pull_request" for rule in rules)):
        raise ReleaseRejected("The active main rules do not match the verified required-check policy.")


def verify_required_checks(settings, commit, read):
    evidence = required_check_evidence(settings, commit, read)
    require_protected_tip(settings, commit, read)
    verify_branch_policy(settings, read, strict=True)
    return evidence


def newest_checked_commit(settings, commits, read):
    """Select the newest first-parent commit with exact required main-push checks."""
    from hosted_compatibility import main_qualification

    repo = repository_path(settings)

    page = read(repo + "/actions/workflows/ci.yml/runs?branch=main&event=push&per_page=100")
    latest = {}
    for run in page["workflow_runs"]:
        commit = run.get("head_sha")
        if (commit not in commits or (run.get("event"), run.get("head_branch")) != ("push", "main")
                or (run.get("head_repository") or {}).get("full_name", "").lower() != settings["repo"].lower()):
            continue
        if type(run.get("id")) is not int or run["id"] <= 0:
            raise ReleaseRejected("GitHub did not return an exact main CI run.")
        if commit not in latest or run["id"] > latest[commit]["id"]:
            latest[commit] = run
    for commit in commits:
        run = latest.get(commit)
        if run is None or (run.get("status"), run.get("conclusion")) != ("completed", "success"):
            continue
        suite = run.get("check_suite_id")
        if type(suite) is not int or suite <= 0:
            raise ReleaseRejected("GitHub did not return the main CI check suite.")
        try:
            evidence = required_check_evidence(settings, commit, read, suite=suite)
        except RequiredChecksNotReady:
            continue
        qualification = main_qualification(repo, evidence, run, read)
        if qualification is not None:
            return {**evidence, "workflow_run_id": run["id"], "check_suite_id": suite,
                    "public_qualification": qualification}
    return None
