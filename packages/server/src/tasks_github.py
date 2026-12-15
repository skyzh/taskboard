"""Read and record recent activity from explicitly linked GitHub work."""

from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import json
import re
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from taskboard_client.github import SOURCE as _SOURCE, linked_source

import tasks_core
from taskboard_server import watcher_identity
import tasks_extensions as extensions
from tasks_github_auth import GitHubRequestBudgetDeferred, read_github_token, shared_github_rest_budget
from tasks_github_ci import read_check_snapshot
import tasks_storage
import tasks_wait_verifier as wait_verifier
import watches


_API_ORIGIN = "https://api.github.com"
_API_VERSION = "2026-03-10"
_STAMP_PULL = re.compile(r"https://stamp\.build/(?:s/[A-Za-z0-9][A-Za-z0-9_-]*/)?github/(.+)")
_PAGE_SIZE = 20
_MAX_RECENT_PAGE_READS = 3
_SOURCE_LIMIT = 10
_MAX_RESPONSE = 2 * 1024 * 1024
_REVIEW_STATES = {"APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED"}
_CHECK_RESULTS = {
    "success": "passed", "failure": "failed", "cancelled": "canceled", "skipped": "skipped",
    "timed_out": "timed out", "action_required": "requires action", "neutral": "neutral",
    "stale": "stale", "startup_failure": "failed to start",
}


@dataclass(frozen=True)
class _Item:
    owner: str
    repo: str
    kind: str
    number: str

    @property
    def url(self):
        return f"https://github.com/{self.owner}/{self.repo}/{self.kind}/{self.number}"

    @property
    def repo_path(self):
        return f"/repos/{self.owner}/{self.repo}"


@dataclass(frozen=True)
class _Update:
    delivery_key: str
    provider_at: str
    actor: str
    kind: str
    message: str
    url: str


@dataclass(frozen=True)
class _ReviewComment(_Update):
    review_id: int
    comment_id: int


class _ReadError(Exception):
    pass


class RefreshDeferred(RuntimeError):
    """An optional scheduled read cannot proceed without spending deploy headroom."""

    def __init__(self, reason, retry_at=None):
        super().__init__(reason)
        self.reason = reason
        self.retry_at = retry_at


def github_request(path, *, token=None):
    request = Request(f"{_API_ORIGIN}{path}", method="GET", headers={
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": _API_VERSION,
        "User-Agent": "raft-tasks-board",
    })
    if token is not None:
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    return request


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _send(upstream, *, read_forbidden=False):
    try:
        budget = shared_github_rest_budget()
        if budget is not None:
            budget.reserve("events", authenticated=upstream.has_header("Authorization"))
    except GitHubRequestBudgetDeferred as error:
        raise RefreshDeferred(error.reason, error.retry_at) from None
    opener = build_opener(_NoRedirect())
    try:
        result = opener.open(upstream, timeout=5)
    except HTTPError as error:
        result = error
    with result:
        status, headers = result.getcode(), dict(result.headers)
        if status != 200 and (status != 403 or not read_forbidden):
            return status, headers, None
        raw = result.read(_MAX_RESPONSE + 1)
        if len(raw) > _MAX_RESPONSE:
            return status, headers, None
    try:
        return status, headers, json.loads(raw)
    except (ValueError, UnicodeError):
        return status, headers, None


def _source(url):
    match = _SOURCE.fullmatch(url) if isinstance(url, str) else None
    if match is None or match[2] in (".", ".."):
        raise _ReadError("invalid_github_source_url")
    return _Item(*match.groups())


def link_github_source(db, task_id, target):
    """Resolve the stored GitHub link and return any newly attached source ID."""
    key, canonical_url = linked_source(target)
    stored_url = canonical_url
    matches = db.execute(
        """
        SELECT sources.source_key, sources.target FROM sources
        LEFT JOIN task_sources ON task_sources.source_id = sources.id AND task_sources.task_id = ?
        WHERE sources.kind = 'github' AND LOWER(sources.target) IN (?, ?)
        ORDER BY task_sources.task_id IS NULL, sources.id
        """,
        (task_id, canonical_url, canonical_url + "/"),
    )
    for source in matches:
        try:
            _, stored_canonical = linked_source(source["target"])
        except ValueError:
            continue
        if stored_canonical == canonical_url:
            key, stored_url = source["source_key"], source["target"]
            break
    source_id = watches.link_source(db, task_id, "github", key, stored_url)
    return key, stored_url, source_id


def _event_url(item, url, api_url, provider_id):
    if isinstance(url, str):
        page, _, fragment = url.partition("#")
        match = _SOURCE.fullmatch(page)
        if (match and (match[1].lower(), match[2].lower(), match[4]) == (
                item.owner.lower(), item.repo.lower(), item.number)
                and re.fullmatch(r"[A-Za-z0-9_-]{1,160}", fragment)):
            return url
    if isinstance(api_url, str) and type(provider_id) is int:
        endpoints = (f"{_API_ORIGIN}{item.repo_path}/issues/{subpath}/{provider_id}"
                     for subpath in ("events", "comments"))
        if api_url.lower() in (endpoint.lower() for endpoint in endpoints):
            return api_url
    return item.url


def _time(raw):
    if isinstance(raw, str):
        try:
            timestamp = datetime.fromisoformat(raw)
            if timestamp.tzinfo is not None:
                return timestamp.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        except (ValueError, OverflowError):
            pass
    return None


def _word(document, field):
    value = document.get(field) if isinstance(document, dict) else None
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.\[\]-]{1,100}", value) else None


def _message(text, fallback):
    if isinstance(text, str):
        return " ".join(text.split())[:500] or fallback
    return fallback


def _commit(item, document):
    sha = document.get("sha")
    committer = document.get("committer")
    date = _time(committer.get("date")) if isinstance(committer, dict) else None
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha) or date is None:
        return None
    author = document.get("author")
    actor = _message(author.get("name"), "GitHub")[:100] if isinstance(author, dict) else "GitHub"
    message = _message(document.get("message"), f"Commit {sha[:7]}")
    url = document.get("html_url")
    commit_urls = (f"https://github.com/{item.owner}/{item.repo}/commit/{sha}", f"{item.url}/commits/{sha}")
    if not isinstance(url, str) or url.lower() not in (candidate.lower() for candidate in commit_urls):
        url = item.url
    return _Update(f"github:committed:{sha}", date, actor, "committed", message, url)


def _update(item, document, *, review=False):
    if not isinstance(document, dict):
        return None
    kind = document.get("event")
    if kind == "committed" and not review:
        return _commit(item, document)
    review = review or kind == "reviewed"
    if review:
        state = document.get("state")
        if not isinstance(state, str) or state.upper() not in _REVIEW_STATES:
            return None  # Pending reviews do not have a submission time.
        kind = f"review-{state.lower().replace('_', '-')}"
    elif not isinstance(kind, str) or not re.fullmatch(r"[a-z_]{1,64}", kind):
        return None

    provider_id = document.get("id")
    if type(provider_id) is not int or provider_id <= 0:
        provider_id = document.get("node_id")
        if not isinstance(provider_id, str) or not re.fullmatch(r"[A-Za-z0-9_+/=-]{1,160}", provider_id):
            return None
    date = _time(document.get("submitted_at" if review else "created_at"))
    if date is None:
        return None
    actor = _word(document.get("user"), "login") or _word(document.get("actor"), "login") or "GitHub"
    fallback = kind.replace("_", " ").replace("-", " ").capitalize()
    message = _message(document.get("body"), fallback)
    key = f"github:{'review' if review else kind}:{provider_id}"
    url = _event_url(item, document.get("html_url"), document.get("url"), provider_id)
    review_id = document.get("pull_request_review_id")
    if (item.kind == "pull" and kind == "review_comment" and type(review_id) is int and review_id > 0
            and type(provider_id) is int):
        if url == item.url:
            url = f"{item.url}#discussion_r{provider_id}"
        return _ReviewComment(key, date, actor, kind, message, url, review_id, provider_id)
    return _Update(key, date, actor, kind, message, url)


def _names(document, field, key):
    entries = document.get(field)
    return [name for entry in entries[:_PAGE_SIZE] if (name := _word(entry, key))] if isinstance(entries, list) else []


def _pull_state(document):
    if document.get("state") not in ("open", "closed"):
        raise _ReadError("invalid_github_response")
    return {
        "state": document["state"],
        "draft": document.get("draft") if type(document.get("draft")) is bool else None,
        "merged": document.get("merged") if type(document.get("merged")) is bool else None,
        "updated_at": _time(document.get("updated_at")),
        "requested_reviewers": _names(document, "requested_reviewers", "login"),
        "requested_teams": _names(document, "requested_teams", "slug"),
    }


def _item_activity_paths(item, review_comments):
    paths = [("timeline", f"{item.repo_path}/issues/{item.number}/timeline")]
    if item.kind == "pull":
        pull = f"{item.repo_path}/pulls/{item.number}"
        paths.append(("reviews", f"{pull}/reviews"))
        if review_comments:
            paths.append(("review_comments", f"{pull}/comments"))
    return paths


def activity_read_bound(item, *, issue_status, review_comments):
    """Budget enough to finish each source without interrupting a page read."""
    return _MAX_RECENT_PAGE_READS * len(_item_activity_paths(item, review_comments)) + int(
        item.kind == "pull" or issue_status
    )


def _squash_commit(item, metadata, merges):
    """Bind one timeline receipt to the exact merged pull on a squash-only repository."""
    if len(merges) != 1:
        raise _ReadError("github_merge_unverified")
    event, at = merges[0], _time(metadata.get("merged_at"))
    commit, url = event.get("commit_id"), event.get("commit_url")
    if (not at or metadata["merged_at"] != at or event.get("created_at") != at
            or not isinstance(commit, str) or not extensions.COMMIT.fullmatch(commit)
            or not isinstance(url, str) or url.lower() != f"{_API_ORIGIN}{item.repo_path}/commits/{commit}".lower()
            or any(row.get("merge_method", "squash") != "squash" for row in (metadata, event))):
        raise _ReadError("github_merge_unverified")
    return commit


def _ci_head(metadata):
    head = metadata.get("head")
    sha = head.get("sha") if isinstance(head, dict) else None
    if not isinstance(sha, str) or not extensions.COMMIT.fullmatch(sha):
        raise _ReadError("invalid_github_check_revision")
    return sha


def ci_job_receipts(item, sha, jobs):
    evidence = []
    for job in jobs:
        if not isinstance(job, dict) or job.get("status") != "completed" or job.get("head_sha") != sha:
            continue
        if _word(job.get("app"), "slug") != "github-actions":
            continue
        run_id, conclusion = job.get("id"), job.get("conclusion")
        date = _time(job.get("completed_at"))
        if (type(run_id) is not int or run_id <= 0 or not date
                or not isinstance(conclusion, str) or conclusion not in _CHECK_RESULTS):
            continue
        name = _message(job.get("name"), "CI job")[:120]
        url = job.get("html_url")
        url_prefix = f"https://github.com/{repository(item)}/"
        if not isinstance(url, str) or not re.fullmatch(
            re.escape(url_prefix) + r"(?:actions/runs/[0-9]+/job/[0-9]+|runs/[0-9]+)", url, re.IGNORECASE,
        ):
            url = f"{item.url}/checks?check_run_id={run_id}"
        key = f"github:ci-job:{run_id}:{date}"
        evidence.append((key, {
            "kind": "ci-job", "at": date, "note": f"{name} {_CHECK_RESULTS[conclusion]}.",
            "links": [("GitHub check", url), ("GitHub pull request", item.url)],
            "context": {"github_repository": repository(item), "github_activity_id": key, "github_source": item.url,
                        "check_run_id": run_id, "job": name, "conclusion": conclusion, "head_sha": sha},
        }))
    return evidence


class GitHubReader:
    """Read public GitHub resources through a pinned REST origin."""

    def __init__(self, *, transport=None, token=None):
        self._transport = transport or _send
        self._token = token

    def _get(self, path, expected):
        try:
            status, headers, document = self._transport(github_request(path, token=self._token))
        except RefreshDeferred:
            raise
        except Exception:
            raise _ReadError("github_unavailable") from None
        headers = {name.lower(): value for name, value in headers.items()}
        if status == 429 or (status == 403 and (
                headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers)):
            raise _ReadError("github_rate_limited")
        if status in (401, 403):
            raise _ReadError("github_access_denied")
        if status in (404, 410):
            raise _ReadError("github_missing_or_inaccessible")
        if 300 <= status < 400:
            raise _ReadError("github_redirect_refused")
        if status != 200:
            raise _ReadError("github_unavailable")
        if not isinstance(document, expected):
            raise _ReadError("invalid_github_response")
        return headers, document

    def _page(self, path, page):
        query = urlencode({"per_page": _PAGE_SIZE, "page": page})
        headers, entries = self._get(f"{path}?{query}", list)
        return headers, entries[:_PAGE_SIZE]

    def _recent(self, path, *, merges=None, before_page=None):
        def read(number):
            if before_page is not None:
                before_page()
            headers, documents = self._page(path, number)
            if merges is not None:
                # Retain proof from every fetched page, independently of the Activity display limit.
                merges.extend(row for row in documents if isinstance(row, dict) and row.get("event") == "merged")
            return headers, documents

        headers, first = read(1)
        link = headers.get("link", "")
        last = re.search(r'<([^>]+)>\s*;\s*rel="last"', link)
        if last is None:
            error = "github_recent_page_unavailable" if 'rel="next"' in link else None
            return first, error
        try:
            target = urlsplit(last[1])
            pages = parse_qs(target.query).get("page", [])
        except ValueError:
            return first, "invalid_github_pagination"
        if (f"{target.scheme}://{target.netloc}" != _API_ORIGIN or len(pages) != 1
                or not re.fullmatch(r"[1-9][0-9]{0,9}", pages[0])):
            return first, "invalid_github_pagination"
        # Use the page number only. The linked item always determines the path.
        page = int(pages[0])
        if page == 1:
            return first, None
        try:
            _, recent = read(page)
        except _ReadError as error:
            return first, str(error)
        if len(recent) < _PAGE_SIZE:
            try:
                previous = first if page == 2 else read(page - 1)[1]
            except _ReadError as error:
                return recent, str(error)
            recent = (previous + recent)[-_PAGE_SIZE:]
        return recent, None

    def read_metadata(self, item, *, merges=None, before_page=None):
        endpoint = "pulls" if item.kind == "pull" else "issues"
        _, metadata = self._get(f"{item.repo_path}/{endpoint}/{item.number}", dict)
        if metadata.get("state") not in ("open", "closed"):
            raise _ReadError("invalid_github_response")
        if item.kind != "pull" or metadata["state"] != "closed" or metadata.get("merged") is not True:
            return metadata
        base = metadata.get("base")
        repo = base.get("repo") if isinstance(base, dict) else None
        full_name = repo.get("full_name") if isinstance(repo, dict) else None
        if (type(metadata.get("number")) is not int or str(metadata["number"]) != item.number
                or not isinstance(full_name, str) or full_name.lower() != repository(item)):
            raise _ReadError("invalid_github_pull_identity")
        # A timeline failure must not discard the PR head required by CI.
        try:
            if merges is None:
                merges = []
                _, warning = self._recent(f"{item.repo_path}/issues/{item.number}/timeline",
                                          merges=merges, before_page=before_page)
                if warning:
                    raise _ReadError(warning)
            commit = _squash_commit(item, metadata, merges)
        except _ReadError as error:
            return {**metadata, "_verified_commit": None, "_merge_error": str(error)}
        return {**metadata, "_verified_commit": commit, "_merge_error": None}

    def _ci_page(self, item, sha, number=1):
        route = f"{item.repo_path}/commits/{sha}/check-runs"
        query = {"filter": "all", "per_page": 100}
        if number > 1:
            query["page"] = number
        return self._get(f"{route}?{urlencode(query)}", dict)

    def completed_ci_jobs(self, item, metadata):
        sha = _ci_head(metadata)
        headers, document = self._ci_page(item, sha)
        jobs = document.get("check_runs")
        if not isinstance(jobs, list):
            raise _ReadError("invalid_github_check_response")
        warning = "github_check_page_truncated" if 'rel="next"' in headers.get("link", "") else None
        return ci_job_receipts(item, sha, jobs[:100]), warning

    def ci_snapshot(self, item, metadata, *, tracked, page_limit, before_extra_page):
        sha = _ci_head(metadata)
        problem = None

        def page(number):
            nonlocal problem
            if number > 1 and not before_extra_page():
                return None
            try:
                return self._ci_page(item, sha, number)
            except _ReadError as error:
                problem = str(error)
                return None

        snapshot = read_check_snapshot(page, head_sha=sha, tracked=tracked, page_limit=page_limit)
        if not snapshot.complete and not problem:
            problem = "github_check_coverage_incomplete"
        return sha, snapshot, problem

    def deployed_commit(self, rule):
        environment = rule.deployment.environment
        projects_url = f"/repos/{rule.repository}"
        query = urlencode({"environment": environment, "per_page": 1})
        _, deployments = self._get(f"{projects_url}/deployments?{query}", list)
        if not deployments or not isinstance(deployment := deployments[0], dict):
            return None
        number = deployment.get("id")
        commit = deployment.get("sha")
        if (type(number) is not int or number <= 0 or deployment.get("environment") != environment
                or not isinstance(commit, str) or not extensions.COMMIT.fullmatch(commit)):
            raise _ReadError("invalid_github_deployment")
        path = f"{projects_url}/deployments/{number}/statuses?per_page=1"
        _, statuses = self._get(path, list)
        if not statuses or not isinstance(status := statuses[0], dict) or status.get("state") != "success":
            return None
        at = _time(status.get("created_at"))
        if at is None or status.get("environment") != environment:
            raise _ReadError("invalid_github_deployment_status")
        return commit, at, f"{_API_ORIGIN}{projects_url}/deployments/{number}"

    def includes_commit(self, repository, merged, deployed):
        if merged == deployed:
            return True
        _, result = self._get(f"/repos/{repository}/compare/{merged}...{deployed}?per_page=1", dict)
        base = result.get("merge_base_commit")
        status = result.get("status")
        base_sha = base.get("sha") if isinstance(base, dict) else None
        if status not in ("ahead", "behind", "diverged", "identical") or not isinstance(base_sha, str):
            raise _ReadError("invalid_github_comparison")
        return status == "ahead" and base_sha == merged

    def _read_item(self, item, *, issue_status=False, review_comments=False, read_metadata=None):
        read_metadata = read_metadata or self.read_metadata
        updates, errors, merges = {}, [], []
        opening = None
        opening_key = f"github:pull-opened:{item.number}"
        for stage, path in _item_activity_paths(item, review_comments):
            try:
                documents, warning = self._recent(path, merges=merges if stage == "timeline" else None)
            except _ReadError as error:
                documents, warning = (), str(error)
            if warning is not None:
                errors.append((stage, warning))
            for document in documents:
                if stage == "review_comments" and isinstance(document, dict):
                    document = {**document, "event": "review_comment"}
                update = _update(item, document, review=stage == "reviews")
                if update is None:
                    continue
                if item.kind == "pull" and update.kind == "opened":
                    opening = replace(update, delivery_key=opening_key)
                else:
                    updates[update.delivery_key] = update
            if warning == "github_rate_limited":
                break
        review_state = metadata = None
        rate_limited = bool(errors and errors[-1][1] == "github_rate_limited")
        if not rate_limited and item.kind == "pull":
            try:
                timeline_failed = any(stage == "timeline" for stage, _ in errors)
                metadata = read_metadata(item, merges=[] if timeline_failed else merges)
                if metadata.get("_merge_error") and not timeline_failed:
                    errors.append(("merge", metadata["_merge_error"]))
                review_state = _pull_state(metadata)
                opened_at = _time(metadata.get("created_at"))
                if opened_at and opening is None:
                    author = _word(metadata.get("user"), "login") or "GitHub"
                    opening = _Update(opening_key, opened_at, author, "opened", "Pull request opened.", item.url)
            except _ReadError as error:
                errors.append(("review_state", str(error)))
        elif not rate_limited and issue_status:
            try:
                metadata = read_metadata(item)
            except _ReadError as error:
                errors.append(("status", str(error)))
        ordered = sorted(updates.values(), key=lambda update: (update.provider_at, update.delivery_key), reverse=True)
        ordinary = [update.delivery_key for update in ordered if not isinstance(update, _ReviewComment)]
        retained = set(ordinary[:_PAGE_SIZE])
        recent = [update for update in ordered if update.delivery_key in retained or isinstance(update, _ReviewComment)]
        if opening is not None:
            recent.append(opening)
        return recent, review_state, errors, metadata


def service_settings(environment, *, raft_sign_in, marketplace):
    """Read the GitHub reader and extension settings for a server launch."""
    enabled = raft_sign_in and not marketplace and environment.get("TASKS_GITHUB_ENABLED") == "1"
    reader = GitHubReader(token=read_github_token(environment.get("TASKS_GITHUB_TOKEN_FILE"))) if enabled else None
    return reader, extensions.configuration(environment.get("TASKS_PROJECT_EXTENSIONS"))


def linked_projects(db, source_id, project_extensions):
    if not project_extensions:
        return {}
    from tasks_knowledge import active_sql

    return {row["id"]: row["project_prefix"] for row in db.execute(
        f"""SELECT tasks.id, tasks.project_prefix FROM tasks JOIN task_sources ON task_sources.task_id = tasks.id
            WHERE task_sources.source_id = ? AND {active_sql(db, 'tasks.id')}""", (source_id,),
    ) if row["project_prefix"] in project_extensions}


def snapshot(item, metadata):
    if not metadata:
        return None, None, None
    if item.kind == "issues":
        return metadata["state"], None, None
    if metadata["state"] == "open":
        return ("draft" if metadata.get("draft") is True else "open"), None, None
    if metadata.get("merged") is False:
        return "closed", None, None
    if metadata.get("merged") is not True:
        return None, None, None
    commit, at = metadata.get("_verified_commit"), _time(metadata.get("merged_at"))
    if not isinstance(commit, str) or not extensions.COMMIT.fullmatch(commit) or at is None:
        return "merged", None, None
    return "merged", commit, at


def repository(item):
    return f"{item.owner}/{item.repo}".lower()


def merge_pull(target):
    if match := _STAMP_PULL.fullmatch(target):
        target = f"https://github.com/{match[1]}"
    _, canonical = linked_source(target)
    item = _source(canonical)
    if item.kind != "pull":
        raise ValueError("Choose the GitHub or Stamp pull request URL.")
    return item


def verified_merge(db, source_id, item, expected, client):
    saved = db.execute(
        "SELECT merged_at FROM github_source_status WHERE source_id = ? AND state = 'merged' AND merge_commit = ?",
        (source_id, expected),
    ).fetchone()
    if saved and saved["merged_at"]:
        return saved["merged_at"]
    if client is None:
        raise LookupError("GitHub fetching is disabled and this merge has no saved confirmation.")
    try:
        metadata = client.read_metadata(item)
        if metadata.get("_merge_error"):
            raise _ReadError(metadata["_merge_error"])
        _, commit, at = snapshot(item, metadata)
    except _ReadError as error:
        raise LookupError(f"GitHub could not confirm the merge ({error}).") from error
    if commit != expected:
        raise ValueError("GitHub has not confirmed this pull request with that merge SHA.")
    return at


def pull_merge_evidence(item, commit, at):
    return {
        "kind": "pull-merged", "at": at, "note": f"GitHub merged pull request #{item.number}.",
        "links": [("GitHub pull request", item.url)],
        "context": {"merge_commit": commit, "github_source": item.url,
                    "github_repository": repository(item), "github_activity_id": f"github:pull-merged:{item.number}"},
    }


def pending_merge_time(db, task_id, source_id, commit):
    row = db.execute("""
        SELECT json_extract(events.context, '$.provider_at') AS provider_at
        FROM github_pending_merge_notifications AS pending JOIN events ON events.id = pending.event_id
        WHERE pending.task_id = ? AND pending.source_id = ? AND pending.observation = ?
    """, (task_id, source_id, f"merged:{commit}")).fetchone()
    return row["provider_at"] if row else None


def record_pull_merge(db, task_id, source_id, item, commit, at, actions, *, release_wait=True, defer_merge_notification=False, watcher=None):
    return extensions.record(db, task_id, source_id, f"merged:{commit}", pull_merge_evidence(item, commit, at),
                             actions, release_wait=release_wait, defer_merge_notification=defer_merge_notification, watcher=watcher)


def observe_metadata(db, source, item, metadata, settings, checked_at, *, update_status=True):
    state, commit, merged_at = snapshot(item, metadata)
    if update_status and any(config.get(extensions.STATUS) or config.get(extensions.EVENTS) for config in settings.values()):
        extensions.save_status(db, source["id"], state, checked_at, merge_commit=commit, merged_at=merged_at)
    if commit is None:
        return set()
    recorded = set()
    for number, config in settings.items():
        rule = config.get(extensions.EVENTS)
        if rule and rule.merge is not None and rule.repository == repository(item):
            record_pull_merge(db, number, source["id"], item, commit, merged_at, rule.merge)
            recorded.add(number)
    return recorded


def activity_rules(settings, item):
    return {
        number: config[extensions.EVENTS].activity
        for number, config in settings.items()
        if config.get(extensions.EVENTS) and config[extensions.EVENTS].repository == repository(item)
        and config[extensions.EVENTS].activity
    }


def report_source_success(db, configured, projects, item, metadata, errors, *, update_status=True, scheduled=False,
                          applied_revisions=None):
    status, _, _ = snapshot(item, metadata)
    accepted_at = tasks_core.timestamp()
    repo = repository(item)
    is_pull = item.kind == "pull"
    failed = {stage for stage, _ in errors}
    for project in sorted(projects):
        options = configured[project]
        if update_status and status is not None and options.get(extensions.STATUS):
            extensions.report_success(db, project, extensions.STATUS, accepted_at)
        rule = options.get(extensions.EVENTS)
        if rule is None or rule.repository != repo or (is_pull and status is None):
            continue
        reads_ci = is_pull and scheduled and rule.ci_jobs is not None
        uses_metadata = is_pull and rule.merge is not None
        applied_revision = applied_revisions.get(project) if is_pull and applied_revisions else None
        if not (rule.activity or reads_ci or uses_metadata or applied_revision is not None):
            continue
        required = {"timeline"} if rule.activity else set()
        if is_pull and any(kind.startswith("review-") for kind in rule.activity):
            required.add("reviews")
        if is_pull and "review_comment" in rule.activity:
            required.add("review_comments")
        if uses_metadata and status == "merged":
            required.update(("merge", "timeline"))
        if reads_ci:
            required.add("checks")
        if not failed.intersection(required):
            extensions.report_success(db, project, extensions.EVENTS, accepted_at, applied_revision=applied_revision)


def _review_comment_details(comments):
    def plain(text):
        return re.sub(r"([\\`*_{}\[\]()#+.!<>|~])", r"\\\1", text)

    return "\n".join(
        f"- {plain(comment['actor'])} ([comment {comment['comment_id']}]({comment['url']})) "
        f"wrote {plain(comment['message'])}"
        for comment in comments
    )


def _save_review_comments(db, source, item, review_id, updates, linked, rules, *, manual, has_extensions):
    """Keep the first Activity and its delivery effects, then append new comment evidence."""
    source_id, source_key = source["id"], source["source_key"]
    group_key = f"github:review-inline:{review_id}"
    observation = f"activity:{group_key}"
    accepted = [update for update in updates if _accept_update(db, source_id, update.delivery_key, manual)]
    if not accepted:
        return 0
    links = [(watches.source_label(source), item.url), ("GitHub review", f"{item.url}#pullrequestreview-{review_id}")]
    saved = 0
    for number in linked:
        policy = rules.get(number, {}).get("review_comment")
        if policy is None and not manual:
            continue
        if policy is not None:
            project = tasks_core.get_task(db, number)["project_prefix"]
            if not watcher_identity.eligible(db, project, watcher_identity.key(project, extensions.EVENTS)):
                continue
        # Pre-grouping deliveries are historical Activity. Receipt keys also
        # let a previous watcher version skip comments already in a group.
        eligible = [update for update in accepted if not (
            (policy is not None or has_extensions)
            and extensions.already_recorded(db, number, source_id, f"activity:{update.delivery_key}")
        )]
        if not eligible:
            continue
        previous = db.execute(
            """SELECT id, context FROM events WHERE task_id = ? AND action IN ('log', 'source-event')
               AND json_extract(context, '$.source_key') = ?
               AND json_extract(context, '$.github_activity_id') = ? ORDER BY id LIMIT 1""",
            (number, source_key, group_key),
        ).fetchone()
        context = tasks_core.event_context(previous) if previous is not None else {}
        comments = {comment["comment_id"]: comment for comment in context.get("github_review_comments", [])}
        new = [update for update in eligible if update.comment_id not in comments]
        if not new:
            continue
        for update in new:
            comments[update.comment_id] = {
                "comment_id": update.comment_id, "delivery_key": update.delivery_key, "provider_at": update.provider_at,
                "actor": update.actor, "message": update.message, "url": update.url,
            }
        ordered = sorted(comments.values(), key=lambda comment: (comment["provider_at"], comment["comment_id"]))
        first = ordered[0]
        context.update(
            source_kind="github", source_key=source_key, provider_at=first["provider_at"],
            event_kind="review_comment", provider_actor=first["actor"], github_repository=repository(item),
            github_activity_id=group_key, github_review_id=review_id, github_review_comments=ordered,
            activity_details=_review_comment_details(ordered),
        )
        noun = "comment" if len(ordered) == 1 else "comments"
        note = f"GitHub review #{review_id} has {len(ordered)} inline {noun}."
        latest = max(new, key=lambda update: (update.provider_at, update.comment_id))
        evidence = {"kind": "review_comment", "at": latest.provider_at, "note": note,
                    "links": links, "context": context}
        if previous is not None:
            db.execute("UPDATE events SET note = ?, context = ? WHERE id = ?", (note, json.dumps(context), previous["id"]))
            if policy is not None:
                wait_verifier.release_github_wait(
                    db, tasks_core.get_task(db, number), source_id, previous["id"],
                    {**evidence, "links": [*links, ("GitHub inline comment", latest.url)]},
                )
        elif policy is not None:
            if not extensions.record(db, number, source_id, observation, evidence, policy):
                continue
            saved += 1
        else:
            status = tasks_core.get_task(db, number)["state"]
            tasks_core.record(db, number, "source-event", "GitHub", status, note, None, links, context)
            saved += 1
        if policy is not None:
            for update in new:
                extensions.accept_delivery(db, number, source_id, f"activity:{update.delivery_key}")
    return saved


def _accept_update(db, source_id, key, manual):
    if manual:
        return watches.accept_delivery(db, source_id, key)
    return db.execute(
        "SELECT 1 FROM source_deliveries WHERE source_id = ? AND delivery_key = ?", (source_id, key),
    ).fetchone() is None


def save_updates(db, source, item, updates, linked, rules, *, manual=False, review_state=None, merged=()):
    from tasks_knowledge import archive_states

    archived = {number for number, row in archive_states(db, linked).items() if row["archived"]}
    linked = [number for number in linked if number not in archived]
    if not linked:
        return 0
    inserted = 0
    review_groups = {}
    has_extensions = manual and tasks_storage.has_table(db, "extension_deliveries")
    for update in reversed(updates):
        if isinstance(update, _ReviewComment):
            review_groups.setdefault(update.review_id, []).append(update)
            continue
        if not _accept_update(db, source["id"], update.delivery_key, manual):
            continue
        if manual:
            # Older ledgers already saved opening events with the timeline's delivery key.
            if update.delivery_key.startswith("github:pull-opened:") and db.execute(
                "SELECT 1 FROM source_deliveries WHERE source_id = ? AND delivery_key LIKE 'github:opened:%' LIMIT 1",
                (source["id"],),
            ).fetchone():
                continue
        links = [(watches.source_label(source), item.url)]
        if update.url != item.url:
            links.append(("GitHub event", update.url))
        context = {"source_kind": "github", "source_key": source["source_key"],
                   "provider_at": update.provider_at, "event_kind": update.kind,
                   "provider_actor": update.actor}
        context["github_repository"] = repository(item)
        context["github_activity_id"] = (
            f"github:pull-merged:{item.number}" if item.kind == "pull" and update.kind == "merged"
            else update.delivery_key
        )
        if update.kind == "closed" and review_state and review_state["merged"] is False:
            context["pull_closed_without_merge"] = True
        note = f"{update.actor}: {update.message}"
        observation = f"activity:{update.delivery_key}"
        effect = False
        for number in linked:
            if update.kind == "merged" and number in merged:
                continue
            policy = rules.get(number, {}).get(update.kind)
            if policy is not None:
                evidence = {"kind": update.kind, "at": update.provider_at, "note": note,
                            "links": links, "context": context}
                effect = extensions.record(db, number, source["id"], observation, evidence, policy) or effect
            elif manual and not (has_extensions and extensions.already_recorded(db, number, source["id"], observation)):
                status = tasks_core.get_task(db, number)["state"]
                tasks_core.record(db, number, "source-event", "GitHub", status, note, None, links, context)
                effect = True
        inserted += int(manual or effect)
    for review_id, comments in review_groups.items():
        inserted += _save_review_comments(
            db, source, item, review_id, comments, linked, rules, manual=manual, has_extensions=has_extensions,
        )
    return inserted


def ingest_linked_github(db, task_id, client, *, project_extensions=None):
    """Fetch configured items and record each new delivery for all linked tasks."""
    if db.in_transaction:
        raise ValueError("GitHub intake requires a connection outside a transaction.")
    tasks_core.get_task(db, task_id)
    project_extensions = project_extensions or {}
    sources = [source for source in watches.linked_sources(db, task_id) if source["kind"] == "github"]
    result = {"task_id": f"T-{task_id}", "items": [], "errors": [], "inserted": 0}
    batch = []
    if len(sources) > _SOURCE_LIMIT:
        result["errors"].append({"source_key": None, "stage": "sources", "error": "github_source_limit_reached"})
    for source in sources[:_SOURCE_LIMIT]:
        key = source["source_key"]
        try:
            item = _source(source["target"])
        except _ReadError as error:
            result["errors"].append({"source_key": key, "stage": "source", "error": str(error)})
            continue
        selected = linked_projects(db, source["id"], project_extensions)
        configured = {number: project_extensions[project] for number, project in selected.items()}
        issue_status = any(config.get(extensions.STATUS) for config in configured.values())
        review_comments = any("review_comment" in rules for rules in activity_rules(configured, item).values())
        checked_at = tasks_core.timestamp()
        updates, review_state, errors, metadata = client._read_item(
            item, issue_status=issue_status, review_comments=review_comments,
        )
        entry = {"source_key": key, "source_url": item.url, "updates": [asdict(update) for update in updates],
                 "review_state": review_state, "inserted": 0}
        result["items"].append(entry)
        result["errors"].extend({"source_key": key, "stage": stage, "error": error} for stage, error in errors)
        if updates or configured:
            batch.append((source, entry, updates, item, metadata, checked_at, set(selected.values()), errors))
    if not batch:
        return result
    with tasks_storage.write(db):
        for source, entry, updates, item, metadata, checked_at, selected, errors in batch:
            linked = tuple(row["task_id"] for row in watches.linked_tasks(db, source["id"]))
            if task_id not in linked:
                result["errors"].append({"source_key": entry["source_key"], "stage": "source",
                                         "error": "github_source_no_longer_linked"})
                continue
            current = linked_projects(db, source["id"], project_extensions)
            configured = {number: project_extensions[project] for number, project in current.items()}
            merged = observe_metadata(db, source, item, metadata, configured, checked_at)
            inserted = save_updates(
                db, source, item, updates, linked, activity_rules(configured, item),
                manual=True, review_state=entry["review_state"], merged=merged,
            )
            report_source_success(db, project_extensions, selected.intersection(current.values()), item, metadata, errors)
            entry["inserted"] += inserted
            result["inserted"] += inserted
    return result
