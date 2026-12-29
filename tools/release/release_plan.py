"""Artifact checks and a disposable release transaction shared by runner designs."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import fcntl
import json
import os
import re
import shutil
import sqlite3
import subprocess
from tempfile import NamedTemporaryFile, TemporaryDirectory, mkstemp


class ReleaseRejected(ValueError):
    """The queue entry could not be applied to the selected target."""

    def __init__(self, message, code="invalid_entry"):
        super().__init__(message)
        self.code = code


class MountedCheckFailed(RuntimeError):
    """Carry the verified smoke check codes to the private operator receipt."""

    def __init__(self, checks):
        super().__init__("The candidate did not pass mounted health checks.")
        self.checks = checks


class SlotCommandFailed(RuntimeError):
    """Carry safe systemd diagnostics to the private operator receipt."""

    def __init__(self, stage, reason, *, returncode=None):
        super().__init__(f"Slot {stage} failed: {reason}.")
        self.diagnostic = {"stage": stage, "reason": reason}
        if returncode is not None:
            self.diagnostic["returncode"] = returncode


def failed_check(error):
    failure = {"failure": type(error).__name__}
    if isinstance(error, MountedCheckFailed):
        failure["failed_checks"] = error.checks
    if isinstance(error, SlotCommandFailed):
        failure["slot_failure"] = error.diagnostic
    return failure


def file_hash(path):
    with path.open("rb") as source:
        return sha256(source.read()).hexdigest()


def write_json(path, value):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        json.dump(value, output, indent=2)
        output.write("\n")
    os.replace(temporary, path)


def verify_manifest(directory, expected):
    directory = Path(directory).resolve(strict=True)
    manifest = directory / "SHA256SUMS"
    if manifest.is_symlink() or file_hash(manifest) != expected:
        raise ReleaseRejected("The artifact manifest does not match the reviewed digest.")
    files = set()
    for line in manifest.read_text(encoding="utf-8").splitlines():
        checksum, separator, name = line.partition("  ")
        relative = Path(name)
        if (
            not separator or not re.fullmatch("[0-9a-f]{64}", checksum)
            or relative.is_absolute() or ".." in relative.parts or not relative.parts
            or relative in files
        ):
            raise ReleaseRejected("The artifact manifest contains an invalid file entry.")
        source = directory / relative
        if source.resolve() != source or not source.is_file() or file_hash(source) != checksum:
            raise ReleaseRejected(f"Artifact verification failed for {relative}.")
        files.add(relative)
    if not files:
        raise ReleaseRejected("The artifact manifest lists no files.")
    return sorted(files)


def check_receipts(entry, *, require_review=True):
    for field in ("ticket", "author") if require_review else ("ticket",):
        value = entry.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ReleaseRejected(f"The release entry needs a {field}.")
    for field in ("candidate", "base"):
        value = entry.get(field)
        if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
            raise ReleaseRejected("Use full SHA-256 digests for the candidate and its base.")
    digest = entry["candidate"]
    checks = entry.get("checks")
    if not isinstance(checks, list) or not checks or any(
        not isinstance(receipt, dict) or receipt.get("candidate") != digest or receipt.get("outcome") != "pass"
        for receipt in checks
    ):
        raise ReleaseRejected("The candidate needs passing check receipts for its exact digest.")
    if not require_review:
        return
    review = entry.get("review")
    reviewer = review.get("reviewer") if isinstance(review, dict) else None
    if (
        not isinstance(reviewer, str) or not reviewer.strip()
        or reviewer == entry["author"] or review.get("candidate") != digest or review.get("outcome") != "pass"
    ):
        raise ReleaseRejected("The candidate needs a passing independent review on its exact digest.")


def copy_release(artifact, stage, digest):
    files = verify_manifest(artifact, digest)
    for relative in [Path("SHA256SUMS"), *files]:
        destination = stage / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(artifact / relative, destination)
    verify_manifest(stage, digest)


def switch_current(current, release):
    with TemporaryDirectory(prefix=".release-link-", dir=current.parent) as temporary:
        candidate = Path(temporary) / "current"
        candidate.symlink_to(release, target_is_directory=True)
        os.replace(candidate, current)


def save_ledger_backup(database, backup):
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(backup)) as destination:
            source.backup(destination)


@dataclass(frozen=True)
class ReleaseLayout:
    current: Path
    releases: Path
    database: Path
    backups: Path
    lock: Path


def hold_path(layout):
    return layout.database.with_name(layout.database.name + ".reporting-hold")


def schema_hold(layout):
    return layout.database.with_name(layout.database.name + ".app-upgrade")


def committed_schema(database):
    info = database.stat()
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT version_num FROM taskboard_schema_revision").fetchall()
    if len(rows) != 1 or not rows[0][0]:
        raise ValueError("Reconcile the ledger revision under writer exclusion.")
    return [info.st_dev, info.st_ino], rows[0][0]


def staged_schema(slots, directory, *args, env=None):
    result = subprocess.run(
        [slots.python, "-E", "-B", directory / "tools/migrate_database.py", *args],
        cwd=directory, env=env, check=True, capture_output=True, text=True,
    )
    return json.loads(result.stdout)


def require_proof(result):
    if result is not True:
        raise ValueError("The operator did not confirm the required upgrade check.")


def pending_upgrade(layout, directory, previous, slots):
    files = verify_manifest(directory, directory.name)
    runner = Path("tools/migrate_database.py")
    if runner not in files:
        if (previous / runner).exists() or Path("packages/server/src/tasks_service.py") in files:
            raise ValueError("Missing staged migration runner.")
        return None  # Standalone release fixtures without a Taskboard service.
    if slots is None or Path("tools/checkout.py") not in files:
        raise ValueError("Use the migration-aware slot operator for this artifact.")
    target = staged_schema(slots, directory, "head")["head"]
    identity, source = committed_schema(layout.database)
    if source == target:
        return None
    if slots.grant is not None or slots.writer_fence is None:
        raise ValueError("Pending migrations require verified exclusion of all writers.")
    plan = {"identity": identity, "source": source, "target": target}
    if not slots.development_fix_forward:
        from release_compatibility import verify_rollback_ledger
        verify_rollback_ledger(slots.python, previous, directory)
    # Require the recovery build to read the upgraded rehearsal ledger.
    require_proof(slots.writer_fence.rehearse(previous, directory, plan))
    return plan


def activate_upgrade(layout, journal, marker, directory, slots, healthy, ticket):
    """Never enter ordinary rollback once there is migration intent."""
    plan = marker["upgrade"]
    port, candidate = marker["slots"]
    if slots is None or port == candidate or set(slots.units) != {port, candidate}:
        raise ValueError("Recover with the original port pair.")
    digest = marker["candidate"]
    fence = slots.writer_fence
    if (fence is None or slots.grant is not None or slots.selected() not in (port, candidate)
            or slots.ledger != layout.database or directory.name != digest):
        raise ValueError("Restore the original migration operator and writer fence.")
    verify_manifest(directory, digest)
    if staged_schema(slots, directory, "head")["head"] != plan["target"]:
        raise ValueError("The candidate migration head changed.")
    hold = schema_hold(layout)
    intent = {"candidate": digest, "journal": str(journal.resolve())}
    if hold.exists() and json.loads(hold.read_text()) != intent:
        raise ValueError("Another application upgrade needs reconciliation.")
    write_json(hold, intent)
    try:
        # Reenter after a crash. The host must keep admission closed on any exception.
        env = fence.exclude(marker)
        if not isinstance(env, dict):
            raise ValueError("Writer exclusion did not supply the serving environment.")
        require_proof(fence.require_exclusive())
        identity, revision = committed_schema(layout.database)
        if identity != plan["identity"] or revision not in (plan["source"], plan["target"]):
            raise ValueError("Ledger or committed migration revision changed.")
        if revision == plan["source"]:
            if slots.selected() != port:
                raise ValueError("Candidate selected before migration.")
            backup = layout.backups / marker["backup"]
            save_ledger_backup(layout.database, backup)
            require_proof(fence.verify_backup(layout.database, backup))
            require_proof(fence.require_exclusive())
            staged_schema(slots, directory, "--db", layout.database, "--portal-reader",
                          "--app-from", revision, "app-upgrade", env=env)
        if committed_schema(layout.database) != (identity, plan["target"]):
            raise ValueError("Migration did not reach the reviewed target.")
        require_proof(fence.require_exclusive())
        if slots.selected() == port:
            slots.prepare(candidate, directory, layout.releases / marker["previous"], forward=True)
            slots.select(candidate)
        else:
            slots.ensure_running(candidate, directory)
        switch_current(layout.current, directory)
        if not healthy(digest):
            raise ValueError("Candidate failed health after migration.")
        require_proof(fence.reconcile_and_open(marker))
        hold.unlink()
    except Exception as error:
        # ReleaseRejected would otherwise become a terminal receipt on this path.
        raise RuntimeError("Reconcile the application upgrade under writer exclusion.") from error
    return {"ticket": ticket, "candidate": digest, "active": digest, "status": "released",
            "backup": marker["backup"], "upgrade": plan}


def check_activation(layout, *, restoring=None):
    """A hold defers work without creating a terminal rejection receipt."""
    if restoring and schema_hold(layout).exists():
        raise ValueError("Reconcile the migration journal before restoring a slot.")
    try:
        raw = hold_path(layout).read_text()
    except FileNotFoundError:
        return
    hold = json.loads(raw)
    if restoring is not None:
        slots, port, digest = restoring
        source = hold["pair"][0]
        info = layout.database.stat()
        if ((port, slots.units[port], digest) == (source["port"], source["unit"], source["manifest"])
                and layout.current.resolve(strict=True) == layout.releases / digest
                and (info.st_dev, info.st_ino) == (hold["device"], hold["inode"])):
            with closing(sqlite3.connect(layout.database.as_uri() + "?mode=ro", uri=True)) as db:
                db.execute("BEGIN")
                revisions = db.execute("SELECT version_num FROM taskboard_schema_revision").fetchall()
                converted = db.execute("SELECT 1 FROM board_settings WHERE key IN "
                                       "('reporting-lines','reporting-lines-before-cutover')").fetchone()
            if (not converted and revisions == [(hold["revision"],)] and all(
                    slots.units[p["port"]] == p["unit"] and
                    slots._release_file(p["port"]).read_text() == p["manifest"] + "\n"
                    for p in hold["pair"])):
                return
    if datetime.now(timezone.utc) >= datetime.fromisoformat(hold["expires"]):
        raise ValueError("Reporting hold expired. Activation remains blocked pending attended review.")
    raise ValueError("Reporting hold active. Keep both compatible slots.")


def run_fixture_release(root, artifact, entry, restart, healthy, journal=None):
    """Replay approved bytes on a disposable target initialized by the test harness."""
    root = Path(root).resolve(strict=True)
    artifact = Path(artifact)
    if not (root / ".tasks-disposable-release-target").is_file():
        raise ReleaseRejected("Select an initialized disposable release target.")
    layout = ReleaseLayout(root / "current", root / "releases", root / "shared" / "tasks.sqlite3",
                           root / "backups", root / ".release-lock")
    return run_release(layout, artifact, entry, restart, healthy, journal)


def run_release(layout, artifact, entry, restart, healthy, journal=None, *, require_review=True, slots=None,
                preflight=None):
    if slots is not None and journal is None:
        raise ValueError("A two-slot release needs an activation journal.")
    with release_lock(layout):
        if preflight is not None:
            preflight()
        return release_locked(layout, artifact, entry, restart, healthy, journal,
                              require_review=require_review, slots=slots)


@contextmanager
def release_lock(layout):
    with layout.lock.open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ReleaseRejected("Another release is already running on the fixture.") from error
        yield lock


def rollback(layout, previous, base, restart, healthy, *, slots=None, prior_port=None, recovering=False):
    try:
        if slots is not None:
            if recovering:
                slots.ensure_running(prior_port, previous)
            else:
                slots.verify(prior_port, previous)
            slots.select(prior_port)
        switch_current(layout.current, previous)
        if slots is None:
            restart()
        if not healthy(base):
            raise RuntimeError("The restored release did not pass mounted health checks.")
    except Exception as error:
        return False, failed_check(error)
    return True, None


def attended_event(record):
    return record.get("decision_answer_launch") or record.get("report_launch")


def attended_launch_result(slots):
    if slots is not None and slots.launch_result is not None:
        return {slots.launch_key: dict(slots.launch_result)}
    return {}


def discard_attended_candidate(slots, port, release, marker):
    if marker and attended_event(marker):
        try:
            slots.stop_unselected_candidate(port, release)
        except (OSError, ValueError, SlotCommandFailed, subprocess.SubprocessError) as error:
            return {"candidate_cleanup_failure": failed_check(error)}
    return {}


def restart_candidate(restart, journal, marker):
    restart()
    if journal is not None:
        marker["restarted"] = True
        write_json(journal, marker)


def forward_failure(layout, candidate, result, failure):
    # The portal follows the selector. Align the local pointer for the next checked build.
    if layout.current.resolve() != candidate:
        verify_manifest(candidate, candidate.name)
        switch_current(layout.current, candidate)
    return {**result, "active": candidate.name, "status": "fix_forward", **failure}


def recover_activation(layout, entry, journal, active, restart, healthy, slots):
    marker = json.loads(journal.read_text(encoding="utf-8"))
    digest, base = entry["candidate"], entry["base"]
    previous_name = marker["previous"]
    if (
        marker["candidate"] != digest or marker["base"] != base
        or Path(previous_name).name != previous_name
    ):
        raise ValueError("Reconcile the existing activation journal with its queued job.")
    previous = (layout.releases / previous_name).resolve(strict=True)
    if previous.parent != layout.releases or active not in (previous, layout.releases / digest):
        raise ValueError("Reconcile the existing activation journal with the active release.")
    try:
        verify_manifest(previous, base)
    except ReleaseRejected as error:
        raise ValueError("Verify the recorded prior release before recovering the job.") from error
    if "upgrade" in marker:
        return activate_upgrade(layout, journal, marker, layout.releases / digest, slots, healthy, entry["ticket"])
    result = {"ticket": entry["ticket"], "candidate": digest, "backup": marker["backup"],
              **marker["execution"]}
    recorded_ports = marker.get("slots")
    if recorded_ports is not None or slots is not None:
        if slots is None or not isinstance(recorded_ports, list) or len(recorded_ports) != 2:
            raise ValueError("Reconcile the journal with the original two-slot operator configuration.")
        prior_port, candidate_port = recorded_ports
        selected = slots.selected()
        if prior_port == candidate_port or selected not in (prior_port, candidate_port):
            raise ValueError("Reconcile the journal with the active Taskboard port selector.")
        if marker.get("development_fix_forward") and not slots.development_fix_forward:
            raise ValueError("Recover this development activation with fix-forward enabled.")
        forward = slots.development_fix_forward and selected == candidate_port
        candidate = layout.releases / digest
        if forward:
            verify_manifest(candidate, digest)
        if decision_event := attended_event(marker):
            if forward:
                launch = "report_launch" if "report_launch" in marker else "decision_answer_launch"
                return forward_failure(layout, candidate, result, {
                    "reason_code": "activation_interrupted",
                    launch: {"decision_event": decision_event, "status": "interrupted"},
                })
            restored, rollback_failure = rollback(
                layout, previous, base, restart, healthy, slots=slots, prior_port=prior_port, recovering=True,
            )
            cleanup = discard_attended_candidate(slots, candidate_port, layout.releases / digest, marker)
            status = "rejected" if selected == prior_port and active == previous else "rolled_back"
            return {**result, "status": status if restored else "rollback_failed",
                    "active": base if restored else None, "reason_code": "activation_interrupted",
                    ("report_launch" if "report_launch" in marker else "decision_answer_launch"): {
                        "decision_event": decision_event, "status": "interrupted"},
                    "rollback_failure": rollback_failure, **cleanup}
        if active == previous and selected == prior_port:
            slots.ensure_running(prior_port, previous)
            if not healthy(base):
                raise ValueError("Verify the prior release before reconciling an interrupted activation.")
            return {**result, "status": "rejected", "active": base, "reason_code": "activation_interrupted"}
        try:
            if selected != candidate_port:
                raise RuntimeError("The port selector returned to the prior release during activation.")
            if not forward:
                verify_manifest(candidate, digest)
            slots.verify(candidate_port, candidate)
            if active != candidate:
                switch_current(layout.current, candidate)
            if not healthy(digest):
                raise RuntimeError("The candidate did not pass health checks.")
        except Exception as error:
            if forward:
                return forward_failure(layout, candidate, result, {
                    "reason_code": "activation_interrupted", **failed_check(error),
                })
            restored, rollback_failure = rollback(
                layout, previous, base, restart, healthy, slots=slots, prior_port=prior_port, recovering=True,
            )
            return {**result, "status": "rolled_back" if restored else "rollback_failed",
                    "active": base if restored else None, "reason_code": "activation_interrupted",
                    **failed_check(error), "rollback_failure": rollback_failure}
        return {**result, "status": "released", "active": digest}
    if active == previous and base != digest:
        restart()
        if not healthy(base):
            raise ValueError("Verify the prior release before reconciling an interrupted activation.")
        return {**result, "status": "rejected", "active": base, "reason_code": "activation_interrupted"}
    try:
        verify_manifest(active, digest)
        if not marker["restarted"]:
            restart_candidate(restart, journal, marker)
        if not healthy(digest):
            raise RuntimeError("The candidate did not pass health checks.")
    except Exception as error:
        restored, rollback_failure = rollback(layout, previous, base, restart, healthy)
        return {**result, "status": "rolled_back" if restored else "rollback_failed",
                "active": base if restored else None, "reason_code": "activation_interrupted",
                **failed_check(error), "rollback_failure": rollback_failure}
    return {**result, "status": "released", "active": digest}


def release_locked(layout, artifact, entry, restart, healthy, journal, *, require_review=True, slots=None):
    check_activation(layout)
    releases = layout.releases
    current = layout.current
    if schema_hold(layout).exists():
        hold = json.loads(schema_hold(layout).read_text())
        if (journal is None or not journal.exists() or hold.get("journal") != str(journal.resolve())
                or "upgrade" not in json.loads(journal.read_text())):
            raise ValueError("Recover the original migration journal first.")
    if journal is not None and journal.exists():
        if not current.is_symlink():
            raise ValueError("Verify the active release pointer before recovering the job.")
        return recover_activation(layout, entry, journal, current.resolve(strict=True), restart, healthy, slots)
    check_receipts(entry, require_review=require_review)
    digest = entry["candidate"]
    if not current.is_symlink():
        raise ReleaseRejected("The target needs an active release pointer.")
    previous = current.resolve(strict=True)
    if previous.parent != releases:
        raise ReleaseRejected("The active release is outside this fixture's release directory.")
    if file_hash(previous / "SHA256SUMS") != entry["base"]:
        raise ReleaseRejected("The active base advanced. Recheck the candidate on the current release.", "stale_base")
    verify_manifest(previous, entry["base"])
    planned_ports = slots.plan(previous) if slots is not None else None

    directory = releases / digest
    if directory.exists():
        verify_manifest(directory, digest)
    else:
        with TemporaryDirectory(prefix=".stage-", dir=releases) as temporary:
            stage = Path(temporary) / "candidate"
            stage.mkdir()
            copy_release(artifact, stage, digest)
            stage.rename(directory)
    upgrade = pending_upgrade(layout, directory, previous, slots)
    descriptor, location = mkstemp(prefix=digest + "-", suffix=".sqlite3", dir=layout.backups)
    os.close(descriptor)
    backup = Path(location)
    if not upgrade:
        save_ledger_backup(layout.database, backup)
    marker = None
    if journal is not None:
        marker = {"candidate": digest, "base": entry["base"], "previous": previous.name,
                  "backup": backup.name, "execution": entry["execution"], "restarted": False}
        if planned_ports is not None:
            marker["slots"] = planned_ports
            if slots.development_fix_forward:
                marker["development_fix_forward"] = True
            if slots.grant is not None:
                marker[slots.launch_key] = slots.grant.decision_event
        if upgrade:
            marker["upgrade"] = upgrade
        write_json(journal, marker)
        if upgrade:
            return activate_upgrade(layout, journal, marker, directory, slots, healthy, entry["ticket"])

    prior_port = None
    if planned_ports is not None:
        prior_port, candidate_port = planned_ports
        try:
            slots.prepare(candidate_port, directory, previous)
        except Exception as failure:
            cleanup = discard_attended_candidate(slots, candidate_port, directory, marker)
            reason = "candidate_slot_unavailable"
            if isinstance(failure, ReleaseRejected) and failure.code in (
                "decision_answer_launch", "report_launch", "report_fallback_unavailable",
            ):
                reason = failure.code
            return {"ticket": entry["ticket"], "candidate": digest, "active": entry["base"],
                    "status": "rejected", "reason_code": reason,
                    **failed_check(failure), **attended_launch_result(slots), **cleanup, "backup": backup.name}
    try:
        if slots is not None:
            slots.select(candidate_port)
        switch_current(current, directory)
        if slots is None:
            restart_candidate(restart, journal, marker)
        if not healthy(digest):
            raise RuntimeError("The candidate did not pass health checks.")
        if marker and attended_event(marker):
            slots.verify_initial_process(candidate_port, directory)
    except Exception as failure:
        if slots is not None and slots.development_fix_forward:
            result = {"ticket": entry["ticket"], "candidate": digest, "backup": backup.name,
                      **attended_launch_result(slots)}
            if slots.selected() == candidate_port:
                return forward_failure(layout, directory, result, failed_check(failure))
            return {**result, "active": entry["base"], "status": "rejected", **failed_check(failure),
                    **discard_attended_candidate(slots, candidate_port, directory, marker)}
        restored, rollback_failure = rollback(
            layout, previous, entry["base"], restart, healthy, slots=slots, prior_port=prior_port,
        )
        cleanup = discard_attended_candidate(slots, candidate_port if slots is not None else None, directory, marker)
        return {
            "ticket": entry["ticket"],
            "candidate": digest,
            "active": entry["base"] if restored else None,
            **attended_launch_result(slots),
            **cleanup,
            "status": "rolled_back" if restored else "rollback_failed",
            **failed_check(failure),
            "rollback_failure": rollback_failure,
            "backup": backup.name,
        }

    return {
        "ticket": entry["ticket"],
        "candidate": digest,
        "active": digest,
        "status": "released",
        "backup": backup.name,
        **attended_launch_result(slots),
    }
