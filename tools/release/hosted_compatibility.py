"""Read public compatibility evidence from the verified main CI run."""

from datetime import datetime
import json

from github_main import GitHubRateLimited, repository_path
from queue_provenance import GIT_COMMIT, SHA256
from release_compatibility import public_pairings_match


PORTABLE = "Portable checks"
QUALIFICATION = "Public release qualification"
STEP = "Qualify public release pairings"
NOTICE = "Taskboard public compatibility"
WORKFLOW = ".github/workflows/ci.yml"


def public_compatibility_proof(settings, gate, read, *, predecessor_commit):
    """Return the proof for a trusted gate and the mounted predecessor commit.

    The caller supplies the exact result of verify_required_checks and the
    same anonymous GitHub reader. The release matrix still verifies the
    proof against both local manifest digests and the active policy.
    """
    repo = repository_path(settings)
    try:
        commit = gate["commit"]
        if (gate["repo"] != settings["repo"] or commit == predecessor_commit
                or any(not isinstance(sha, str) or GIT_COMMIT.fullmatch(sha) is None
                       for sha in (commit, predecessor_commit))):
            return None
        portable = gate["checks"][PORTABLE]
        job_id, app_id = portable["run_id"], portable["app_id"]
        if not all(type(value) is int and value > 0 for value in (job_id, app_id)):
            return None
        return _read_proof(repo, commit, predecessor_commit, job_id, app_id, read)
    except GitHubRateLimited:
        raise
    except (KeyError, OSError, RecursionError, TypeError, ValueError):
        return None


def main_qualification(repo, gate, run, read):
    """Bind selection to the push pair, even when the installed release is older."""
    try:
        portable = gate["checks"][PORTABLE]
        return _read_proof(repo, gate["commit"], None, portable["run_id"], portable["app_id"], read, run=run)
    except (KeyError, RecursionError, TypeError, ValueError):
        return None


def _successful_job(job, repo, name, commit, job_id):
    return (job["id"], job["name"], job["head_sha"], job["head_branch"], job["status"], job["conclusion"],
            job["check_run_url"]) == (job_id, name, commit, "main", "completed", "success",
                                      f"https://api.github.com{repo}/check-runs/{job_id}")


def _read_proof(repo, commit, predecessor_commit, job_id, app_id, read, *, run=None):
    portable = read(f"{repo}/actions/jobs/{job_id}")
    if not _successful_job(portable, repo, PORTABLE, commit, job_id):
        return None
    run_id, attempt = portable["run_id"], portable["run_attempt"]
    if not all(type(value) is int and value > 0 for value in (run_id, attempt)):
        return None

    if run is None:
        run = read(f"{repo}/actions/runs/{run_id}")
    repo_name = repo.removeprefix("/repos/")
    if (run["id"], run["head_sha"], run["head_branch"], run["event"], run["path"], run["run_attempt"],
        run["head_repository"]["full_name"], run["repository"]["full_name"], run["status"], run["conclusion"]) != (
        run_id, commit, "main", "push", WORKFLOW, attempt, repo_name, repo_name, "completed", "success",
    ):
        return None

    current = _qualification_job(repo, commit, job_id, app_id, run_id, attempt, read)
    if current is None:
        return None
    job, check, annotations = current
    if predecessor_commit is not None:
        return _read_notice(annotations, commit, predecessor_commit)
    if check["check_suite"]["id"] != run["check_suite_id"]:
        return None

    evidence = {"job_id": job["id"], "run_attempt": attempt}
    if annotations == [] and attempt > 1:
        source = _carried_notice(repo, run, job, check, job_id, app_id, read)
        if source is None:
            return None
        evidence["notice_source"], annotations = source
    notice = _read_notice(annotations, commit, None)
    return {**evidence, **notice} if notice is not None else None


def _qualification_job(repo, commit, job_id, app_id, run_id, attempt, read):
    page = read(f"{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
    jobs = page["jobs"]
    if not isinstance(jobs, list) or page["total_count"] != len(jobs) or len(jobs) >= 100:
        return None
    matching = [job for job in jobs if job["name"] == QUALIFICATION]
    if len(matching) != 1:
        return None
    job = matching[0]
    proof_job_id = job["id"]
    if (type(proof_job_id) is not int or proof_job_id <= 0 or proof_job_id == job_id
            or (job["run_id"], job["run_attempt"]) != (run_id, attempt)
            or not _successful_job(job, repo, QUALIFICATION, commit, proof_job_id)):
        return None
    steps = [step for step in job["steps"] if step["name"] == STEP]
    if len(steps) != 1 or (steps[0]["status"], steps[0]["conclusion"]) != ("completed", "success"):
        return None

    check_url = f"{repo}/check-runs/{proof_job_id}"
    check = read(check_url)
    if (check["id"], check["name"], check["head_sha"], check["app"]["id"], check["status"],
        check["conclusion"]) != (proof_job_id, QUALIFICATION, commit, app_id, "completed", "success"):
        return None
    return job, check, read(f"{check_url}/annotations?per_page=100")


def _carried_notice(repo, run, job, check, portable_id, app_id, read):
    """Trace a copied successful job back to its execution, never to a different push."""
    fields = ("id", "workflow_id", "path", "head_sha", "head_branch", "event", "check_suite_id")
    run_id = run["id"]
    start = datetime.fromisoformat(job["started_at"])
    end = datetime.fromisoformat(job["completed_at"])
    if (start.tzinfo is None or end < start or type(job["runner_id"]) is not int or job["runner_id"] <= 0
            or type(run["workflow_id"]) is not int or run["workflow_id"] <= 0):
        return None
    # Bound extra GitHub requests and stop at the first break in the chain.
    for _ in range(3):
        attempt = run["run_attempt"] - 1
        if (attempt < 1 or check["output"]["annotations_count"] != 0
                or end >= datetime.fromisoformat(run["run_started_at"])):
            return None
        previous = read(f"{repo}/actions/runs/{run_id}/attempts/{attempt}")
        if (previous["run_attempt"] != attempt or previous["status"] != "completed"
                or any(previous[key] != run[key] for key in fields)
                or any(previous[key]["full_name"] != run[key]["full_name"]
                       for key in ("repository", "head_repository"))):
            return None
        prior = _qualification_job(repo, run["head_sha"], portable_id, app_id, run_id, attempt, read)
        if prior is None:
            return None
        original, check, annotations = prior
        if (check["check_suite"]["id"] != run["check_suite_id"] or original["id"] == job["id"]
                or any(original[key] != job[key] for key in ("runner_id", "started_at", "completed_at", "steps"))):
            return None
        if start >= datetime.fromisoformat(previous["run_started_at"]):
            if not isinstance(annotations, list) or check["output"]["annotations_count"] != len(annotations):
                return None
            return {"job_id": original["id"], "run_attempt": attempt}, annotations
        if annotations != []:
            return None
        run, job = previous, original
    return None


def _read_notice(annotations, commit, predecessor_commit):
    if not isinstance(annotations, list) or len(annotations) >= 100:
        return None
    matches = [entry for entry in annotations if isinstance(entry, dict)
               and (entry.get("title"), entry.get("annotation_level")) == (NOTICE, "notice")]
    if len(matches) != 1:
        return None
    message = matches[0].get("message")
    if not isinstance(message, str) or len(message) > 8192:
        return None
    envelope = json.loads(message)
    if not isinstance(envelope, dict) or envelope.get("after") != commit:
        return None
    proof, before = envelope.get("proof"), envelope.get("before")
    if not isinstance(proof, dict):
        return None
    if predecessor_commit is not None:
        return proof if before == predecessor_commit else None
    candidate, base = proof.get("candidate"), proof.get("base")
    if (not isinstance(before, str) or not GIT_COMMIT.fullmatch(before) or before in (commit, "0" * 40)
            or not all(isinstance(value, str) and SHA256.fullmatch(value) for value in (candidate, base))
            or not public_pairings_match(proof, candidate, base)):
        return None
    return {"before": before, "after": commit, "proof": proof}
