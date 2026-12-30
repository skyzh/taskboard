"""Apply approved Taskboard app jobs through an already authorized service owner."""

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
from functools import partial
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import tarfile
import time
from uuid import uuid4

from local_queue import checked_results, drain_queue, elapsed_ms, fixture_verifier, queue_lock, write_json
from notification_worker import checked_worker, exec_notification_worker, schedule_args
from publish_receipt import publish_outcome, release_event, signed_in_service
from queue_provenance import GIT_COMMIT, ticket_number
from release_plan import (
    schema_hold, committed_schema, check_activation, attended_event, MountedCheckFailed, ReleaseLayout, ReleaseRejected, file_hash, release_lock, release_locked, run_release, verify_manifest,
)
from release_slots import ReleaseSlots
from stage_transfer import extract_transfer


SERVICE_NAME = re.compile(r"[A-Za-z0-9_.@-]+\.service")
RETRY_ATTEMPT = re.compile(r"[0-9a-f]{32}")
CHECKED_RESULT_NAME = re.compile(r"release-main-[0-9a-f]{40}(?:-retry-[0-9a-f]{32})?\.json")
TEMPORARY_HEALTH_FAILURES = {"request_failed", "unexpected_http_502", "unexpected_http_503", "unexpected_http_504"}
STARTUP_ATTEMPTS = 8


def require_operator(config):
    if type(config.get("operator_uid")) is not int or config["operator_uid"] != os.getuid():
        raise ValueError("Run under the existing authorized Taskboard service account.")


def deployment_layout(data):
    current = Path(data["current"]).absolute()
    return ReleaseLayout(
        current,
        Path(data["releases"]).resolve(strict=True),
        Path(data["ledger"]).resolve(strict=True),
        Path(data["backups"]).resolve(strict=True),
        Path(data["lock"]).absolute(),
    )


def service_restart(unit, run=subprocess.run):
    if not isinstance(unit, str) or not SERVICE_NAME.fullmatch(unit) or unit.startswith("-"):
        raise ValueError("Set the existing Taskboard user service unit.")

    def restart():
        run(["systemctl", "--user", "restart", unit], check=True, timeout=45)

    return restart


def mounted_verifier(layout, package, package_manifest, python, mount, avatars,
                     run=subprocess.run, pause=time.sleep, *, slots=None):
    package = Path(package).resolve(strict=True)
    verify_manifest(package, package_manifest)
    if not avatars:
        raise ValueError("Configure an expected mounted avatar for the release smoke check.")

    def healthy(expected):
        verify_manifest(package, package_manifest)
        command = [python, "-B", package / "release_smoke.py", "--mount-url", mount,
                   "--manifest", layout.current / "SHA256SUMS", "--manifest-sha256", expected]
        if slots is not None:
            release = layout.current.resolve(strict=True)
            branding = slots.startup_branding(release)
            if branding.credit is not None:
                index = Path("web/dist/index.html")
                if index not in verify_manifest(release, expected):
                    raise MountedCheckFailed([{"name": "branding", "reason": "missing_sealed_index"}])
                expected_html = branding.document((release / index).read_bytes(), slots.mount_path)
                command.extend(["--branded-index-sha256", sha256(expected_html).hexdigest()])
        for avatar in avatars:
            command.extend(["--avatar", avatar])
        for attempt in range(STARTUP_ATTEMPTS):
            try:
                result = run(command, capture_output=True, text=True, timeout=75)
            except subprocess.TimeoutExpired as error:
                raise MountedCheckFailed([{"name": "smoke", "reason": "timeout"}]) from error
            try:
                receipt = json.loads(result.stdout)
            except (TypeError, ValueError) as error:
                raise MountedCheckFailed([{"name": "smoke", "reason": "invalid_receipt"}]) from error
            if not isinstance(receipt, dict) or receipt.get("schema_version") != 1:
                raise MountedCheckFailed([{"name": "smoke", "reason": "invalid_receipt"}])
            if not result.returncode and receipt.get("status") == "pass":
                if receipt.get("manifest_sha256") == expected:
                    return True
                raise MountedCheckFailed([{"name": "smoke", "reason": "manifest_sha256_mismatch"}])
            checks = receipt.get("checks")
            failures = [
                {"name": check["name"], "reason": check["reason"]}
                for check in checks if isinstance(check, dict) and check.get("status") == "fail"
                and isinstance(check.get("name"), str) and isinstance(check.get("reason"), str)
            ] if isinstance(checks, list) else []
            starting = any(check["name"] == "health" and check["reason"] in TEMPORARY_HEALTH_FAILURES
                           for check in failures)
            if not starting or attempt == STARTUP_ATTEMPTS - 1:
                raise MountedCheckFailed(failures or [{"name": "smoke", "reason": "failed_without_details"}])
            pause(1)

    return healthy


def apply_app(layout, artifact, job, restart, healthy, journal=None, *, slots=None):
    if job.get("portal"):
        raise ReleaseRejected("Use the existing coordinated app and portal release lane.", "portal_scope")
    return run_release(layout, artifact, job, restart, healthy, journal, slots=slots)


def checked_main_receipt(config, commit, attempt=None):
    if GIT_COMMIT.fullmatch(commit) is None:
        raise ValueError("Provide the full main commit.")
    if attempt is not None and RETRY_ATTEMPT.fullmatch(attempt) is None:
        raise ValueError("Use a 32-character lowercase hexadecimal retry attempt ID.")
    suffix = f"-retry-{attempt}" if attempt is not None else ""
    return Path(config["queue"]) / "results" / f"release-main-{commit}{suffix}.json"


def retry_origin(config, commit):
    receipt = checked_main_receipt(config, commit)
    if not receipt.is_file():
        raise ReleaseRejected("The checked commit has no original rejected outcome to retry.")
    outcome = json.loads(receipt.read_text(encoding="utf-8"))
    if outcome.get("commit") != commit or outcome.get("status") != "rejected":
        raise ReleaseRejected("A checked retry requires the original rejected outcome for that commit.")
    return outcome


def require_reconciled_retries(original_receipt, current_receipt=None):
    for journal in original_receipt.parent.glob(f"{original_receipt.stem}-retry-*.activation"):
        result = journal.with_suffix(".json")
        if result != current_receipt and not result.is_file():
            raise ReleaseRejected(
                f"Reconcile the interrupted Pi activation journal {journal.name} before retrying.",
                "activation_unreconciled",
            )


def attended_activation(journal):
    return journal.is_file() and attended_event(json.loads(journal.read_text(encoding="utf-8")))


def incomplete_attended_recovery(outcome):
    status = outcome.get("status")
    if status in {"released", "fix_forward"}:
        expected_active = outcome.get("candidate")
    elif status in {"rejected", "rolled_back"}:
        expected_active = outcome.get("base")
    else:
        return True
    return (outcome.get("candidate_cleanup_failure") is not None
            or not expected_active or outcome.get("active") != expected_active)


def attended_recovery_required(journal):
    return ReleaseRejected(
        f"Reconcile the attended Pi activation journal {journal.name} before another release.",
        "activation_unreconciled",
    )


def require_reconciled_attended_receipt(receipt, outcome):
    journal = receipt.with_suffix(".activation")
    if incomplete_attended_recovery(outcome) and (attended_event(outcome) or attended_activation(journal)):
        raise attended_recovery_required(journal)


def require_reconciled_attended_launches(receipt):
    for journal in sorted(receipt.parent.glob("release-main-*.activation")):
        result = journal.with_suffix(".json")
        if result == receipt or not attended_activation(journal):
            continue
        if not result.is_file() or incomplete_attended_recovery(json.loads(result.read_text(encoding="utf-8"))):
            raise attended_recovery_required(journal)

    # An explicit attended failure remains authoritative independently of its journal.
    for result in sorted(receipt.parent.glob("release-main-*.json")):
        if result == receipt or not CHECKED_RESULT_NAME.fullmatch(result.name):
            continue
        outcome = json.loads(result.read_text(encoding="utf-8"))
        if attended_event(outcome) and incomplete_attended_recovery(outcome):
            raise attended_recovery_required(result.with_suffix(".activation"))


def check_schema_receipt(layout, receipt, *, slots=None, journal=None):
    if schema_hold(layout).exists():
        raise ValueError("Reconcile the pending migration before receipt reuse.")
    if "upgrade" in receipt:
        plan = receipt["upgrade"]
        if slots is not None and slots.writer_fence is not None and journal and journal.is_file():
            marker = json.loads(journal.read_text())
            if any(marker.get(k) != receipt[k] for k in ("candidate", "base", "upgrade")):
                raise ValueError("Reconcile the migration receipt with the original activation.")
            directory = layout.releases / marker["candidate"]
            if slots.writer_fence.confirm_open_owner(marker, directory, None) is True:
                return
        if committed_schema(layout.database) != (plan["identity"], plan["target"]):
            raise ValueError("The current ledger no longer matches the migration receipt.")


def read_main_state(config, layout, commit, *, attempt=None, slots=None):
    receipt = checked_main_receipt(config, commit, attempt)
    queue = receipt.parent.parent
    queue.mkdir(mode=0o700, parents=True, exist_ok=True)
    with queue_lock(queue):
        original = retry_origin(config, commit) if attempt is not None else None
        if receipt.is_file():
            outcome = json.loads(receipt.read_text(encoding="utf-8"))
            check_schema_receipt(layout, outcome, slots=slots, journal=receipt.with_suffix(".activation"))
            require_reconciled_attended_receipt(receipt, outcome)
        else:
            require_reconciled_attended_launches(receipt)
            if receipt.with_suffix(".activation").is_file():
                raise ReleaseRejected("An activation was interrupted before saving its outcome. Reconcile the Pi journal.")
            if attempt is not None:
                require_reconciled_retries(checked_main_receipt(config, commit))
            outcome = None
        return {"outcome": outcome, "active": file_hash(layout.current / "SHA256SUMS"),
                **({"original": original} if original is not None else {})}


def checked_transfer(commit, artifact, job):
    """Bind the verified transfer to the trusted build host’s checked revision."""
    # extract_transfer has already verified every file against the supplied digest.
    digest = file_hash(artifact / "SHA256SUMS")
    if digest != job["candidate"]:
        raise ReleaseRejected("Transferred manifest differs from the checked build.", "artifact")
    return [{"schema_version": 1, "status": "pass", "manifest_sha256": digest,
             "commit": commit, "base": job["base"],
             "checks": [{"id": "artifact-manifest", "status": "pass"}]}]


def receive_checked_main(config, layout, commit, candidate, base, source, verify, restart, healthy, *,
                         slots=None, attempt=None, preflight=None, bind_health=None, update_installed=False):
    if any(re.fullmatch("[0-9a-f]{64}", digest) is None for digest in (candidate, base)):
        raise ValueError("Provide full candidate and active-base digests.")
    if attempt is not None and preflight is None:
        raise ValueError("Use the checked hosted runner to authorize a retry.")
    receipt = checked_main_receipt(config, commit, attempt)
    queue = receipt.parent.parent
    ticket = config.get("queue_ticket", "T-78")
    ticket_number(ticket)
    receipt.parent.mkdir(parents=True, exist_ok=True)
    journal = receipt.with_suffix(".activation")
    with TemporaryDirectory(prefix=".transfer-", dir=queue) as staging:
        artifact = Path(staging)
        extract_transfer(source, artifact, candidate)
        with queue_lock(queue), ExitStack() as locks:
            original = retry_origin(config, commit) if attempt is not None else None
            if original is not None and (original["candidate"], original["base"]) != (candidate, base):
                raise ReleaseRejected("A checked retry requires the original artifact and active base.")
            if receipt.is_file():
                result = json.loads(receipt.read_text(encoding="utf-8"))
                if (result["commit"], result["candidate"], result["base"]) != (commit, candidate, base):
                    raise ReleaseRejected("The stored result belongs to different release inputs.")
                check_schema_receipt(layout, result, slots=slots, journal=journal)
                require_reconciled_attended_receipt(receipt, result)
                return result
            require_reconciled_attended_launches(receipt)
            if attempt is not None:
                require_reconciled_retries(checked_main_receipt(config, commit), current_receipt=receipt)
            activation = json.loads(journal.read_text(encoding="utf-8")) if journal.is_file() else None
            if (activation is not None and attended_event(activation)
                    and (activation["candidate"], activation["base"]) != (candidate, base)):
                raise ReleaseRejected("Reconcile the attended Pi activation with its original candidate and base.",
                                      "activation_unreconciled")
            saved = activation["execution"].get("operator_config_sha256") if activation else None
            installed = None
            if saved or update_installed:
                identity = sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
                if activation and (saved != identity or (activation["candidate"], activation["base"]) != (candidate, base)):
                    raise ReleaseRejected("Recover the installed update with the original settings and release.")
            if bind_health:
                healthy, installed = bind_health(bool(saved) or (update_installed and activation is None))
            if (saved or update_installed) and installed is None:
                raise ReleaseRejected("Use the installed operator to recover the original checked update.")
            started = datetime.now(timezone.utc)
            stage = "artifact"
            try:
                job = {"ticket": ticket, "candidate": candidate, "base": base}
                reports = activation["execution"]["checks"] if activation is not None else verify(artifact, job)
                job["checks"] = checked_results(job, reports)
                job["execution"] = {"checks": reports, "started_at": started.isoformat()}
                stage = "deployment"
                if installed is not None:
                    job["execution"]["operator_config_sha256"] = identity
                    locks.enter_context(release_lock(layout))
                    check_activation(layout)
                    if preflight is not None:
                        preflight()
                    installed.prepare(activation is not None)
                    result = release_locked(layout, artifact, job, restart, healthy, journal,
                                            require_review=False, slots=slots)
                    if result["status"] == "released":
                        result["installed_update"] = {**installed.changed, "manifest": candidate,
                                                      "worker": "pinned" if installed.pin else "managed"}
                else:
                    result = run_release(layout, artifact, job, restart, healthy, journal,
                                         require_review=False, slots=slots, preflight=preflight)
            except ReleaseRejected as error:
                # The first attempt can create migration intent inside release_locked.
                # A rejection receipt would hide that journal on every subsequent retry.
                if saved or (journal.is_file() and "upgrade" in json.loads(journal.read_text(encoding="utf-8"))):
                    raise
                result = {"ticket": ticket, "candidate": candidate, "status": "rejected",
                          "reason_code": stage if error.code == "invalid_entry" else error.code,
                          "reason": str(error)}
            finished = datetime.now(timezone.utc)
            result.update(release_id=receipt.stem, commit=commit, base=base,
                          at=finished.isoformat(timespec="milliseconds"),
                          deploy_ms=elapsed_ms(started.isoformat(), finished))
            if original is not None:
                result["retry_of"] = original["release_id"]
            output = receipt
            if incomplete_attended_recovery(result) and attended_activation(journal):
                output = receipt.with_name(f"{receipt.stem}.attended-failure-{uuid4().hex}.json")
            write_json(output, result)
            if installed is not None and (result["status"] == "released" or (
                    result["status"] == "fix_forward" and installed.verified)):
                installed.finish()
            return result


def project_checked_main(config, layout, commit, activity_url, python, run, *, attempt=None):
    mount = config["mount"].rstrip("/")
    if not re.fullmatch(re.escape(mount) + r"/#event-[1-9][0-9]*-log", activity_url):
        raise ValueError("Use the exact Activity permalink on the configured board.")
    receipt = checked_main_receipt(config, commit, attempt)
    result = json.loads(receipt.read_text(encoding="utf-8"))
    with TemporaryDirectory(prefix=".projection-", dir=receipt.parent) as directory:
        projection = Path(directory) / "release.json"
        write_json(projection, release_event(result, receipt_url=activity_url))
        launched = run([python, "-B", layout.current / "tasks", "--db", layout.database,
                        "release-event", projection], capture_output=True, text=True, check=True, timeout=30)
    return json.loads(launched.stdout)


def wire_writer_fence(layout, slots, host, checked_main, update_installed):
    # Deliberate dependency injection only. No CLI or config switch supplies host proof.
    from writer_fence import WriterFence
    if not checked_main or slots is None or update_installed or not slots.development_fix_forward:
        raise ValueError("Install and verify the upgrade operator independently first.")
    if not callable(getattr(host, "target_ready", None)):
        raise ValueError("Partial coverage cannot authorize migration without a reviewed target.")
    slots.writer_fence = WriterFence(layout, slots, host)


def run_config(config, record, run=subprocess.run, *, checked_main=None, candidate=None, base=None,
               activity_url=None, read_state=False, source=None, restore_selected_slot=False,
               attempt=None, preflight=None, decision_answer=None, report=None, update_installed=False,
               writer_host=None):
    require_operator(config)
    layout = deployment_layout(config)
    python = config.get("python", sys.executable)
    if restore_selected_slot:
        with release_lock(layout):
            ReleaseSlots(config["slots"], layout.database, run=run).restore_selected(layout)
        return None
    if read_state:
        slots = None
        if writer_host is not None:
            slots = ReleaseSlots(config["slots"], layout.database, run=run)
            wire_writer_fence(layout, slots, writer_host, checked_main, update_installed)
            slots.writer_fence.separate_sender = "notification_worker" in config
        return read_main_state(config, layout, checked_main, attempt=attempt, slots=slots)
    if activity_url is not None:
        return project_checked_main(config, layout, checked_main, activity_url, python, run, attempt=attempt)
    if "notification_worker" in config and "release_observation_worker" in config:
        raise ValueError("Choose managed worker restart or independent worker observation.")
    slot_options = {}
    if report is not None:
        if (decision_answer or attempt or "slots" not in config or preflight is None
                or (checked_main, candidate, base) != (report.commit, report.candidate, report.base)):
            raise ValueError("Reports requires a fresh checked two-slot release and matching staged bytes.")
        slot_options = {"report": report, "claim_records": Path(config["ci_state"]) / "hosted-deployments"}
    if decision_answer is not None:
        if (checked_main, base) != (decision_answer.commit, decision_answer.base) or attempt is not None or "slots" not in config:
            raise ValueError("An attended Edit answer grant requires the exact fresh two-slot release.")
        slot_options = {"decision_answer": decision_answer, "claim_records": Path(config["ci_state"]) / "hosted-deployments"}
    slots = ReleaseSlots(config["slots"], layout.database, run=run, **slot_options) if "slots" in config else None
    if writer_host is not None:
        wire_writer_fence(layout, slots, writer_host, checked_main, update_installed)
        slots.writer_fence.separate_sender = "notification_worker" in config
    package, pin = config["checks_package"], config["checks_manifest"]
    restart = service_restart(config["unit"], run)
    mounted = mounted_verifier(layout, package, pin, python, config["mount"], config.get("avatars", ()), run,
                               slots=slots)

    def bind_health(enabled):
        if enabled and writer_host is not None:
            raise ValueError("Cannot combine pending operator replacement and fenced recovery.")
        healthy, installed = mounted, None
        if enabled:
            from installed_update import InstalledUpdate

            if not checked_main or slots is None or not ("notification_worker" in config or "release_observation_worker" in config):
                raise ReleaseRejected("Automatic operator updates require checked slots and a managed or pinned worker.")
            installed = InstalledUpdate(config, layout, candidate, base, run)
            if installed.operator != Path(__file__).resolve().parents[2]:
                raise ReleaseRejected("The configured operator must be the running installed package.")
            healthy = installed.wrap(mounted)
        if "notification_worker" in config:
            worker = config["notification_worker"]
            schedule = schedule_args(config, layout)
            worker_restart = service_restart(worker["unit"], run)
            healthy = checked_worker(healthy, worker["unit"], worker["status"], worker["scope_config"], worker_restart,
                                     schedule=schedule, run=run)
        if writer_host is not None:
            # checked_worker may start a scheduled tick. During a fenced migration
            # use private mounted probes and require paused-sender proof at reopen.
            normal = healthy
            def healthy(expected):
                if slots.writer_fence.closed is not None:
                    return mounted(expected)
                return normal(expected)
        return healthy, installed

    if checked_main is not None:
        verify = partial(checked_transfer, checked_main)
        return receive_checked_main(config, layout, checked_main, candidate, base, source, verify, restart, mounted,
                                    slots=slots, attempt=attempt, preflight=preflight, bind_health=bind_health,
                                    update_installed=update_installed)
    verify = fixture_verifier(package, pin, python, config["suites"])
    healthy, _ = bind_health(False)
    return drain_queue(config["queue"], layout, config["artifacts"], verify, restart, healthy, record,
                       partial(apply_app, slots=slots))


def read_operator_config(path):
    metadata = path.stat()
    if metadata.st_uid != os.getuid() or metadata.st_mode & 0o022:
        raise ValueError("The operator configuration must have an authorized owner and private write access.")
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="Private existing-operator configuration.")
    parser.add_argument("--record-service", help="Record outcomes through this already signed-in Tasks service.")
    parser.add_argument("--checked-main", help="Receive the exact checked main transfer from the build host.")
    parser.add_argument("--candidate", help="Exact transfer manifest SHA-256.")
    parser.add_argument("--base", help="Exact active manifest SHA-256 used for compatibility.")
    parser.add_argument("--attempt-id", help="Select a retry receipt for readback or projection.")
    parser.add_argument("--notification-worker-pin", nargs=3, metavar=("RELEASE_DIR", "MANIFEST", "COMMIT"),
                        help="Restore the worker from a staged checked release and its original metadata.")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--activity-url", help="Project the saved outcome linked to its exact Activity event.")
    action.add_argument("--read-state", action="store_true", help="Read the Pi manifest and any saved outcome.")
    action.add_argument("--restore-selected-slot", action="store_true", help="Start the configured pinned slot at boot.")
    action.add_argument("--run-notification-worker", nargs=2, metavar=("SCOPE_CONFIG", "STATUS"), type=Path,
                        help="Run enrolled notifications from the selected release and operator interpreter.")
    parser.add_argument("--writer-generation", help="Literal approved digest for this queued managed action.")
    args = parser.parse_args()
    if args.notification_worker_pin is not None and not args.run_notification_worker:
        parser.error("Use --notification-worker-pin with --run-notification-worker.")
    if args.run_notification_worker and (args.checked_main or args.record_service):
        parser.error("Run the notification worker as a standalone operator action.")
    if args.checked_main is None and any((args.candidate, args.base, args.activity_url, args.read_state)):
        parser.error("The selected operation requires --checked-main.")
    if args.attempt_id is not None and not (args.checked_main and (args.activity_url or args.read_state)):
        parser.error("Use --attempt-id here only to read or project an existing checked retry.")
    if args.checked_main and args.record_service:
        parser.error("The checked-main build host publishes its outcome.")
    if args.restore_selected_slot and (args.checked_main or args.record_service):
        parser.error("Restore the selected slot as a standalone operator action.")
    if args.checked_main and not (args.activity_url or args.read_state) and not (args.candidate and args.base):
        parser.error("The checked transfer needs --candidate and --base.")
    if (args.activity_url or args.read_state) and (args.candidate or args.base):
        parser.error("Read or project a saved outcome without a new transfer.")
    try:
        config = read_operator_config(args.config)
        require_operator(config)
        if (args.run_notification_worker or args.restore_selected_slot
                or ("slots" in config and not (args.read_state or args.activity_url))):
            from managed_start import preflight, require_generation
            require_generation(config["slots"], args.writer_generation)
            preflight(Path(config["ledger"]).resolve(strict=True), args.writer_generation)
        if args.run_notification_worker:
            exec_notification_worker(config, deployment_layout(config), *args.run_notification_worker,
                                     worker_pin=args.notification_worker_pin)
            return 0
        invoke = signed_in_service(args.record_service) if args.record_service else None

        def record(outcome):
            if invoke is not None:
                publish_outcome(invoke, outcome)
            print(json.dumps(outcome), flush=True)

        outcome = run_config(config, record, checked_main=args.checked_main, candidate=args.candidate,
                             base=args.base, activity_url=args.activity_url, read_state=args.read_state,
                             source=sys.stdin.buffer, restore_selected_slot=args.restore_selected_slot,
                             attempt=args.attempt_id)
        if args.checked_main:
            print(json.dumps(outcome), flush=True)
    except (OSError, KeyError, ValueError, MountedCheckFailed, subprocess.SubprocessError, tarfile.TarError) as error:
        parser.exit(1, f"Release operator: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
