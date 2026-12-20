"""Project the checked-main selector and later mounted service evidence into release watches."""

from datetime import datetime, timezone
from http.client import HTTPException
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from fallback_worker import worker_matches
from github_main import repository_path
from notification_worker import _private_json, _roster, _STOPPED, schedule_matches, schedule_args
from operator_deploy import checked_main_receipt
from publish_release_wait import read_mount_status
from release_plan import release_lock, write_json
from tasks_release_info import METADATA_NAME
from queue_provenance import GIT_COMMIT, SHA256, event_time, full_hash


def eligible(gate, *, main_tip, candidates):
    """Use the selector's gate only after verifying branch policy and the protected tip.

    candidates is forward_main_commits, newest first. An older checked candidate
    can win while the tip is pending. Never substitute the tip for the candidate.
    """
    if not gate or not candidates or candidates[0] != main_tip:
        raise ValueError("No current checked-main selection.")
    commit = full_hash(gate, "commit", GIT_COMMIT)
    if commit not in candidates or not GIT_COMMIT.fullmatch(main_tip):
        raise ValueError("The selection is outside the protected first-parent window.")
    repository_path(gate)
    workflow, suite = gate.get("workflow_run_id"), gate.get("check_suite_id")
    # A rerun can reuse both the workflow and the suite. Bind the check runs too.
    checks = gate.get("checks") or {}
    runs = [checks[name].get("run_id") for name in sorted(checks)]
    if (not runs or any(type(n) is not int or n <= 0 for n in (workflow, suite, *runs))
            or len(set(runs)) != len(runs)):
        raise ValueError("Use one completed main push with distinct required check runs.")
    return {
        "repo": gate["repo"], "condition": "eligible", "commit": commit, "main_tip": main_tip,
        "attempt": ":".join(map(str, (workflow, suite, *runs))),
    }


def _web_release(selection, outcome, active, served, health):
    commit = full_hash(selection, "commit", GIT_COMMIT)
    manifest = full_hash(outcome, "candidate", SHA256)
    release_id = outcome.get("release_id")
    if (selection.get("condition") != "eligible" or outcome.get("status") != "released"
            or not isinstance(release_id, str)
            or not re.fullmatch(rf"release-main-{commit}(?:-retry-[0-9a-f]{{32}})?", release_id)
            or any(row.get("commit") != commit for row in (outcome, active, served))
            or outcome.get("active") != manifest or active.get("manifest") != manifest
            or health.get("status") != "ok"):
        raise ValueError("The release and healthy serving revision must agree.")
    at = event_time(outcome)
    if any(event_time({"at": row.get("deployed_at")}) != at for row in (active, served)):
        raise ValueError("The active release and mount have different deployment times.")

    return {
        "repo": selection["repo"], "condition": "deployed", "commit": commit,
        "main_tip": selection["main_tip"], "attempt": release_id, "deployed_at": at,
    }


def deployed(selection, outcome, *, active, served, health, worker, pid, enrollment, board_wide=False, now=None):
    """Require a matching operator result, current mount and a completed notification tick.

    Supply active-release.json, /api/v1/release, /healthz and the current
    managed sender snapshot. enrollment is the configured notification roster.
    Do not publish private scope data. Later ticks identify the same deployment.
    """
    observation = _web_release(selection, outcome, active, served, health)
    if worker.get("commit") != observation["commit"] or worker.get("manifest") != outcome["candidate"]:
        raise ValueError("The release, serving revision and worker must agree.")
    at = observation["deployed_at"]
    scopes = worker.get("scopes") or []
    if (type(pid) is not int or pid <= 0 or worker.get("pid") != pid
            or worker.get("enrolled") != len(enrollment)
            or _roster(scopes, board_wide=board_wide) != enrollment
            or any((row.get("scope") == "board") != board_wide for row in scopes)):
        raise ValueError("Check the current worker process and enrolled scopes.")
    running = [row for row in scopes if row.get("status") not in _STOPPED]
    if not running or worker.get("active") != len(running):
        raise ValueError("No confirmed active sender roster.")
    current = now or datetime.now(timezone.utc)
    for row in running:
        # The startup 'running' status can precede the first sender tick.
        observed = event_time({"at": row.get("observed_at")})
        if (row.get("status") not in {"idle", "awaiting_idle", "accepted", "already_accepted"}
                or not datetime.fromisoformat(at) < datetime.fromisoformat(observed) <= current):
            raise ValueError("Wait for a successful sender tick after deployment.")
    return observation


def _independent_deployment(config, layout, selection, outcome, active, served, health):
    observation = _web_release(selection, outcome, active, served, health)
    pin = config["release_observation_worker"]
    if ("notification_worker" in config or not isinstance(pin, dict) or pin.keys() != {"plan", "sha256"}
            or not Path(pin["plan"]).is_absolute()):
        raise ValueError("Use one independently pinned private sender plan without managed restart.")
    plan = _private_json(Path(pin["plan"]), expected_sha256=full_hash(pin, "sha256", SHA256))
    if (plan["enrolled"] != 17 or not worker_matches(
            config, layout, plan, after=datetime.fromisoformat(observation["deployed_at"]))):
        raise ValueError("Wait for all 17 pinned sender scopes to complete a fresh tick after deployment.")
    return observation


def project(config, layout, records, observation, *, locks=()):
    """Run the matching serving CLI in the existing operator environment."""
    if not os.environ.get("TASKS_PROJECT_EXTENSIONS"):
        raise ValueError("Configure the same project extensions as the serving board.")
    with TemporaryDirectory(prefix=".observation-", dir=records) as directory:
        path = Path(directory) / "observation.json"
        now = datetime.now(timezone.utc)
        if "trial" in observation:
            observed_at = event_time({"at": observation.get("observed_at")})
            if not datetime.fromisoformat(observation["deployed_at"]) <= datetime.fromisoformat(observed_at) <= now:
                raise ValueError("Invalid trial observation time.")
        else:
            observed_at = now.isoformat().replace("+00:00", "Z")
        write_json(path, {**observation, "observed_at": observed_at})
        subprocess.run([config.get("python", sys.executable), "-B", layout.current / "tasks",
                        "--db", layout.database, "release-observation", path],
                       capture_output=True, check=True, timeout=30, pass_fds=tuple(f.fileno() for f in locks))


def selected_candidate(gate, main, candidates):
    observation = eligible(gate, main_tip=main, candidates=candidates)
    # forward_main_commits is the operator's bounded, newest-first Git first-parent walk.
    observation["ancestors"] = candidates[candidates.index(observation["commit"]) + 1:]
    return observation


def observe_selection(config, layout, records, gate, main, candidates):
    with release_lock(layout):
        project(config, layout, records, selected_candidate(gate, main, candidates))


def save_pending(records, gate, main, candidates):
    # Only a successful activation may replace an earlier pending observation.
    write_json(records / "pending-deployment-observation.json", selected_candidate(gate, main, candidates))


def observe_deployment(config, layout, records, active):
    """Retry only the currently mounted release, from the existing deploy timer."""
    pending = records / "pending-deployment-observation.json"
    if not pending.is_file():
        return
    selection = _private_json(pending)
    if selection["commit"] != active or selection["repo"] != config["github"]["repo"]:
        # A later slot has superseded this candidate, or the mount is unknown.
        return
    with release_lock(layout):
        served, health = read_mount_status(config["mount"].rstrip("/"))
        outcome = _private_json(checked_main_receipt(config, active))
        metadata = _private_json(layout.releases / METADATA_NAME)
        if "release_observation_worker" in config:
            observation = _independent_deployment(config, layout, selection, outcome, metadata, served, health)
        else:
            worker = config["notification_worker"]
            scopes = _private_json(Path(worker["scope_config"]))
            board_wide = scopes.get("board_wide", False)
            enrollment = _roster(scopes["scopes"], board_wide=board_wide)
            status = _private_json(Path(worker["status"]))
            if not schedule_matches(status, schedule_args(config, layout)):
                raise ValueError("Wait for a healthy notification scheduler on the serving ledger.")
            pid = subprocess.run(["systemctl", "--user", "show", "--value", "--property=MainPID", worker["unit"]],
                                 capture_output=True, text=True, check=True, timeout=5)
            observation = deployed(selection, outcome, active=metadata,
                                   served=served, health=health, worker=status, pid=int(pid.stdout),
                                   enrollment=enrollment, board_wide=board_wide)
        observation["ancestors"] = selection["ancestors"]
        project(config, layout, records, observation)
        pending.unlink()


def try_observation(operation, *args):
    """A watch failure never replaces a deployment decision or leaks private status."""
    try:
        operation(*args)
    except (OSError, HTTPException, LookupError, AttributeError, TypeError, ValueError, OverflowError,
            subprocess.SubprocessError) as error:
        print(f"Release watch {operation.__name__} failed ({type(error).__name__}).", file=sys.stderr)
