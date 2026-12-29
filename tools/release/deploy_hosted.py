"""Deploy new protected GitHub main revisions on the authorized Pi operator."""

import argparse
from datetime import datetime, timezone
from functools import partial
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from ci_watch import build_checked_commit, git, resolve_commit
from decision_answer_launch import DecisionAnswerLaunch
from deploy_main import predecessor_for
from github_main import (
    GitHubRateLimited, newest_checked_commit, protected_tip, read_github, repository_path,
    require_protected_tip, respect_rate_limit, verify_branch_policy, verify_required_checks,
)
from hosted_compatibility import public_compatibility_proof
from local_queue import queue_lock, write_json
from operator_deploy import RETRY_ATTEMPT, deployment_layout, read_operator_config, require_operator, run_config
from qualify_public_ci import NODE_VERSION
from queue_provenance import GIT_COMMIT, SHA256
from release_compatibility import run_matrix, verify_policy_receipt
from release_plan import check_activation, ReleaseRejected, file_hash, verify_manifest
from release_observation import observe_deployment, observe_selection, save_pending, try_observation
from report_launch import ReportLaunch
from deployment_trial import observe_trial
from stage_transfer import stage_transfer
from tasks_github_auth import GitHubRequestBudgetDeferred, read_github_token
from tasks_release_info import METADATA_NAME, release_info
from verify_pi_browser_archives import CHROMIUM_BINARY_SHA256, CHROMIUM_VERSION


MAIN_REF = "refs/heads/main"
MAIN_CHECK_WINDOW = 20


def public_source(settings):
    repo = repository_path(settings).removeprefix("/repos/")
    return f"https://github.com/{repo}.git"


def git_main_tip(settings):
    result = subprocess.run(
        ["git", "ls-remote", "--exit-code", "--refs", public_source(settings), MAIN_REF],
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, capture_output=True, text=True, check=True, timeout=15,
    )
    fields = result.stdout.split()
    if len(fields) != 2 or fields[1] != MAIN_REF or GIT_COMMIT.fullmatch(fields[0]) is None:
        raise ReleaseRejected("GitHub did not return an exact SHA for main.")
    return fields[0]


def fetch_commit(repo, settings, commit):
    subprocess.run(
        ["git", "-C", repo, "fetch", "--no-tags", public_source(settings), MAIN_REF],
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, capture_output=True, check=True, timeout=90,
    )
    if resolve_commit(repo, "FETCH_HEAD") != commit:
        raise ReleaseRejected("GitHub main advanced before fetching the checked revision.")


def forward_main_commits(repo, active, main):
    revision = main
    if active is not None:
        if git(repo, "merge-base", active, main).decode().strip() != active:
            raise ReleaseRejected("The current release is outside the protected main history.")
        revision = f"{active}..{main}"
    return git(repo, "rev-list", "--first-parent", f"--max-count={MAIN_CHECK_WINDOW}", revision).decode().splitlines()


def save_running_release(layout, evidence, outcome):
    build = evidence["build"]
    active = file_hash(layout.current / "SHA256SUMS")
    if (outcome["commit"] != build["commit"]
            or not outcome["active"] == outcome["candidate"] == build["candidate"] == active):
        raise ReleaseRejected("The saved operator result does not match the running release.")
    write_json(layout.releases / METADATA_NAME, {
        "manifest": outcome["active"],
        "commit": outcome["commit"],
        "built_at": build["built_at"],
        "deployed_at": outcome["at"],
    })


def deploy_once(config, *, tip=git_main_tip, read=read_github, fetch=fetch_commit, operate=run_config,
                retry_commit=None, attempt=None, reuse_public_proof=False, trust_protected_merge=False,
                decision_answer=None, newest_checked_main=False, stage_report=False, report=None,
                config_path=None, writer_host=None):
    require_operator(config)
    if writer_host is not None:
        operate = partial(operate, writer_host=writer_host)
    if (retry_commit is None) != (attempt is None) or (attempt is not None and (
        GIT_COMMIT.fullmatch(retry_commit) is None or RETRY_ATTEMPT.fullmatch(attempt) is None
    )):
        raise ValueError("A retry requires the full protected commit and a 32-character hexadecimal attempt ID.")
    if trust_protected_merge and (attempt is not None or reuse_public_proof):
        raise ValueError("Trusting the merge gate requires a fresh deploy with the full local compatibility matrix.")
    if decision_answer is not None and (not trust_protected_merge or "slots" not in config):
        raise ValueError("Use the attended Edit answer grant only with a fresh protected-merge two-slot deployment.")
    if newest_checked_main and (trust_protected_merge or attempt is not None or reuse_public_proof):
        raise ValueError("The checked-main timer uses its own fresh release selection and full local matrix.")
    if stage_report or report is not None:
        if not newest_checked_main or "slots" not in config or decision_answer or (stage_report and report):
            raise ValueError("Use one Reports operation with checked main and two slots.")
        if report:
            report.require_open()
    settings = config["github"]
    if read is read_github and not trust_protected_merge:
        token = read_github_token(settings.get("token_file"))
        if newest_checked_main and token is None:
            raise ValueError("Configure github.token_file for authenticated main CI polling.")
        read = partial(read_github, token=token)
    layout = deployment_layout(config)
    state = Path(config["ci_state"])
    records = state / "hosted-deployments"
    records.mkdir(mode=0o700, parents=True, exist_ok=True)
    with queue_lock(records) as queue:
        # Arming also owns this lock. Surface expiry even on an unchanged tip.
        if not stage_report:
            check_activation(layout)
        active = release_info(layout.current)["commit"]
        read = None if trust_protected_merge else respect_rate_limit(read, records / "github-rate-limit.json")
        if newest_checked_main:
            ordinary = not stage_report and report is None
            trial = "deployment_trial" in config
            observe = ordinary and not trial and config.get("release_observations") is True
            if ordinary and trial:
                try_observation(observe_trial, config, config_path, layout, records, active, queue)
            if observe and config_path is not None:
                # A process may have been suspended before acquiring the queue lock.
                try:
                    observe = read_operator_config(config_path) == config
                except (OSError, ValueError):
                    observe = False
            if observe:
                try_observation(observe_deployment, config, layout, records, active)
            try:
                main = protected_tip(settings, read)
                if active == main:
                    return {"commit": main, "status": "unchanged"}
                fetch(Path(config["repo"]), settings, main)
                candidates = forward_main_commits(config["repo"], active, main)
                gate = newest_checked_commit(settings, candidates, read)
                if gate is None:
                    return {"commit": active, "main": main, "status": "awaiting-main-ci"}
                verify_branch_policy(settings, read, strict=False)
                require_protected_tip(settings, main, read)
                if stage_report or report:
                    if gate["commit"] != main or (report and report.commit != main):
                        raise ReleaseRejected("Reports requires the exact checked protected tip.")
                    if stage_report:
                        build = build_checked_commit(config["repo"], state, main, config.get("python", sys.executable))
                        verify_manifest(state / "artifacts" / build["candidate"], build["candidate"])
                        write_json(records / f"reports-{main}.json", build)
                        return {"status": "staged", "build": build, "base": file_hash(layout.current / "SHA256SUMS")}
                if observe:
                    try_observation(observe_selection, config, layout, records, gate, main, candidates)
                outcome = deploy_changed(config, layout, records, gate["commit"], tip=tip, read=read, fetch=fetch,
                                         operate=operate, protected_main=main, checked_main_gate=gate, report=report)
                if observe and outcome["status"] == "released":
                    try_observation(save_pending, records, gate, main, candidates)
                return outcome
            except GitHubRateLimited as error:
                return {"commit": active, "status": "rate-limited", "retry_at": error.retry_at}
            except GitHubRequestBudgetDeferred as error:
                return {"commit": active, "status": "rate-limited", "reason": error.reason, "retry_at": error.retry_at}
        commit = tip(settings)
        if decision_answer is not None:
            decision_answer.require_open()
            if commit != decision_answer.commit:
                raise ReleaseRejected("The protected tip does not match the attended Edit answer grant.")
        if retry_commit is not None and commit != retry_commit:
            raise ReleaseRejected("The rejected commit is no longer the protected main tip.")
        if attempt is None and active == commit:
            return {"commit": commit, "status": "unchanged"}
        try:
            return deploy_changed(config, layout, records, commit, tip=tip, read=read, fetch=fetch, operate=operate,
                                  attempt=attempt, reuse_public_proof=reuse_public_proof,
                                  decision_answer=decision_answer)
        except GitHubRateLimited as error:
            return {"commit": commit, "status": "rate-limited", "retry_at": error.retry_at}
        except GitHubRequestBudgetDeferred as error:
            return {"commit": active, "status": "rate-limited", "reason": error.reason, "retry_at": error.retry_at}


def record_staged_failure(records, commit, candidate, stage, error):
    if not (
        isinstance(commit, str) and GIT_COMMIT.fullmatch(commit)
        and isinstance(candidate, str) and SHA256.fullmatch(candidate)
    ):
        return
    invocation = os.environ.get("INVOCATION_ID", "")
    attempt = invocation if re.fullmatch(r"[0-9a-f]{32}", invocation) else uuid4().hex
    if isinstance(error, ReleaseRejected):
        reason = "rejected"
    elif isinstance(error, subprocess.SubprocessError):
        reason = "command_failed"
    elif isinstance(error, OSError):
        reason = "io_error"
    else:
        reason = "operation_failed"
    try:
        write_json(records / "last-staged-failure.json", {
            "schema_version": 1,
            "attempt": attempt,
            "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "commit": commit,
            "candidate": candidate,
            "status": "unconfirmed",
            "stage": stage,
            "reason_code": reason,
        })
    except OSError:
        print("Could not save the private staged deployment failure receipt.", file=sys.stderr)


def matching_public_runtime(policy, python):
    try:
        module = Path(policy["playwright_module"]).resolve(strict=True)
        package = json.loads(module.with_name("package.json").read_text(encoding="utf-8"))
        if (not module.is_file() or module.name != "index.mjs"
                or (package["name"], package["version"]) != ("playwright-core", "1.65.1")):
            return False
        binary = Path(policy["browser_executable"]).resolve(strict=True)
        if not binary.is_file():
            return False
        with binary.open("rb") as source:
            if file_digest(source, "sha256").hexdigest() != CHROMIUM_BINARY_SHA256:
                return False
        for command, expected in ((python, "Python 3.13.5"), (policy.get("node", "node"), f"v{NODE_VERSION}")):
            if subprocess.check_output([command, "--version"], text=True, timeout=5).strip() != expected:
                return False
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError):
        return False
    return True


def proof_for_active_release(settings, gate, read, current, base, policy, python):
    if policy.get("unavailable_action") is not None:
        return None
    try:
        active = current.resolve(strict=True)
        if file_hash(active / "SHA256SUMS") != base:
            return None
    except OSError:
        return None
    predecessor = release_info(active)["commit"]
    if predecessor is None or not matching_public_runtime(policy, python):
        return None
    return public_compatibility_proof(settings, gate, read, predecessor_commit=predecessor)


def deploy_changed(config, layout, records, commit, *, tip, read, fetch, operate, attempt=None,
                   reuse_public_proof=False, decision_answer=None, protected_main=None, checked_main_gate=None, report=None):
    settings = config["github"]
    state = records.parent
    python = config.get("python", sys.executable)
    original_checked = records / f"{commit}.json"
    checked = original_checked if attempt is None else records / f"{commit}-retry-{attempt}.json"
    attempt_args = {"attempt": attempt} if attempt is not None else {}
    gate = checked_main_gate
    if gate is None and read is not None and not checked.is_file():
        gate = verify_required_checks(settings, commit, read)
    target = operate(config, lambda _: None, checked_main=commit, read_state=True, **attempt_args)
    outcome = target["outcome"]
    if outcome is None:
        if decision_answer is not None and target["active"] != decision_answer.base:
            raise ReleaseRejected("The active manifest does not match the attended Edit answer grant.")
        if read is not None and gate is None:
            gate = verify_required_checks(settings, commit, read)
        preparation_started_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        timings = {}
        started = monotonic()

        def finish_stage(name):
            nonlocal started
            finished = monotonic()
            timings[name] = round((finished - started) * 1000)
            started = finished

        if attempt is None:
            if protected_main is None:
                fetch(Path(config["repo"]), settings, commit)
            if decision_answer is not None:
                git_ids = git(config["repo"], "show", "-s", "--format=%T%n%P", commit).decode().splitlines()
                if git_ids != [decision_answer.tree, decision_answer.parent]:
                    raise ReleaseRejected("The candidate tree or sole Git parent differs from the attended Edit answer grant.")
            if report:
                build = json.loads((records / f"reports-{commit}.json").read_text(encoding="utf-8"))
                if (build["commit"], build["candidate"], target["active"]) != (report.commit, report.candidate, report.base):
                    raise ReleaseRejected("The staged Reports release or fallback changed.")
                verify_manifest(state / "artifacts" / report.candidate, report.candidate)
            else:
                build = build_checked_commit(config["repo"], state, commit, python)
            finish_stage("fetch_and_build")
        else:
            original = target["original"]
            if target["active"] != original["base"]:
                raise ReleaseRejected("The active base changed after the rejected release.", "stale_base")
            if not original_checked.is_file():
                raise ReleaseRejected("The rejected release has no saved checked build metadata.")
            build = json.loads(original_checked.read_text(encoding="utf-8"))["build"]
            if build["commit"] != commit or build["candidate"] != original["candidate"]:
                raise ReleaseRejected("The saved build does not match the rejected artifact.")
            finish_stage("load_saved_build")
        candidate = build["candidate"]
        artifact = state / "artifacts" / candidate
        stage = "compatibility"
        try:
            base = target["active"]
            predecessor = predecessor_for(config, state, base)
            policy = json.loads(Path(config["compatibility_policy"]).read_text(encoding="utf-8"))
            matrix_inputs = {}
            if reuse_public_proof and attempt is None:
                proof = proof_for_active_release(settings, gate, read, layout.current, base, policy, python)
                if proof is not None:
                    matrix_inputs = {"public_proof": proof, "browser_version": CHROMIUM_VERSION}
            scope = {}
            if config.get("slots", {}).get("development_fix_forward") is True:
                scope["development_fix_forward"] = True
            matrix = run_matrix(artifact, candidate, predecessor, base, policy, python, **matrix_inputs, **scope)
            verify_policy_receipt(matrix, candidate, base, policy, predecessor, **scope)
            finish_stage("compatibility")
            evidence = {"build": build, "compatibility": matrix,
                        "preparation_started_at": preparation_started_at, "timings_ms": timings}
            if read is None:
                evidence["git"] = {"repo": settings["repo"], "ref": MAIN_REF, "commit": commit}
            else:
                evidence["github"] = gate

            def retry_preflight():
                require_protected_tip(settings, commit, read)
                verify_policy_receipt(matrix, candidate, base, policy, predecessor, **scope)

            def main_preflight():
                require_protected_tip(settings, protected_main, read)
                if newest_checked_commit(settings, [commit], read) != gate:
                    raise ReleaseRejected("The selected main release qualification changed.")
                if report:
                    report.require_open()
                    if git(config["repo"], "show", "-s", "--format=%T%n%P", commit).decode().splitlines() != [
                        report.tree, report.parent,
                    ]:
                        raise ReleaseRejected("Reports requires the approved tree and sole parent.")

            stage = "transfer"
            with TemporaryDirectory(prefix=".package-", dir=records) as directory:
                archive = Path(directory) / "release.tar"
                stage_transfer(artifact, candidate, archive)
                finish_stage("transfer_staging")
                stage = "protected_tip"
                if protected_main is not None:
                    main_preflight()
                    attempt_args["preflight"] = main_preflight
                    evidence["github"] = {**gate, "main_tip": protected_main}
                elif read is not None:
                    require_protected_tip(settings, commit, read)
                elif tip(settings) != commit:
                    raise ReleaseRejected("GitHub main advanced before activating the fetched revision.")
                finish_stage("final_protected_tip")
                stage = "checked_receipt"
                write_json(checked, evidence)
                with archive.open("rb") as source:
                    stage = "operator_handoff"
                    if "operator_update" in config and gate is not None and read is not None:
                        attempt_args["update_installed"] = True
                    outcome = operate(config, lambda _: None, checked_main=commit, candidate=candidate,
                                      base=base, source=source, **attempt_args,
                                      **({"preflight": retry_preflight} if attempt is not None else {}),
                                      **({"report": report} if report else {}),
                                      **({"decision_answer": decision_answer} if decision_answer is not None else {}))
        except (GitHubRateLimited, GitHubRequestBudgetDeferred):
            raise
        except Exception as error:
            # Preserve the launcher exit while leaving a diagnostic for a staged attempt.
            if outcome is None:
                record_staged_failure(records, commit, candidate, stage, error)
            raise
    elif checked.is_file():
        evidence = json.loads(checked.read_text(encoding="utf-8"))
    else:
        raise ReleaseRejected("This commit has a saved release without hosted build metadata.")

    if outcome["status"] in {"released", "fix_forward"}:
        save_running_release(layout, evidence, outcome)
    return {**outcome, "evidence": evidence}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="Private Pi operator configuration.")
    parser.add_argument("--retry-commit", help="Exact still-protected main commit with a saved rejection.")
    parser.add_argument("--attempt-id", help="Explicit attempt ID for this checked retry.")
    parser.add_argument("--reuse-public-proof", action="store_true",
                        help="Use an exact hosted proof for a fresh release. Checked retries use the full matrix.")
    parser.add_argument("--trust-protected-merge", action="store_true",
                        help="Trust the GitHub PR merge gate and use Git and the full local compatibility matrix.")
    parser.add_argument("--newest-checked-main", action="store_true",
                        help="Poll authenticated GitHub checks and deploy the newest eligible main-push commit.")
    parser.add_argument("--decision-answer-launch-grant", type=Path,
                        help="Private exact one-use grant for an attended Edit answer startup.")
    parser.add_argument("--stage-report", action="store_true", help="Build the checked tip for manifest review only.")
    parser.add_argument("--report-launch-grant", type=Path, help="Private one-use Reports launch approval.")
    parser.add_argument("--writer-generation", help="Pin the approved generation before queuing a slot start.")
    args = parser.parse_args(argv)
    try:
        launch = ({"decision_answer": DecisionAnswerLaunch.read(args.decision_answer_launch_grant)}
                  if args.decision_answer_launch_grant is not None else {})
        if args.stage_report:
            launch["stage_report"] = True
        if args.report_launch_grant:
            launch["report"] = ReportLaunch.read(args.report_launch_grant)
        config = read_operator_config(args.config)
        if "slots" in config:
            from managed_start import preflight, require_generation
            require_operator(config)
            require_generation(config["slots"], args.writer_generation)
            preflight(Path(config["ledger"]).resolve(strict=True), args.writer_generation)
        if config.get("release_observations") or "deployment_trial" in config:
            launch["config_path"] = args.config
        outcome = deploy_once(config, retry_commit=args.retry_commit,
                              attempt=args.attempt_id, reuse_public_proof=args.reuse_public_proof,
                              trust_protected_merge=args.trust_protected_merge,
                              newest_checked_main=args.newest_checked_main, **launch)
    except (OSError, KeyError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Deploy protected main: {error}\n")
    print(json.dumps(outcome))
    return int(outcome["status"] not in {"released", "staged", "unchanged", "rate-limited", "awaiting-main-ci"})


if __name__ == "__main__":
    raise SystemExit(main())
