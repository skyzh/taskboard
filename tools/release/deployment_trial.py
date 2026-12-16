"""Offline candidate for one exact, deployment-only checked-main observation."""

from contextlib import closing
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
import re
import sqlite3
from types import SimpleNamespace

import fallback_worker as worker
from notification_worker import _private_json, _roster, schedule_args
from operator_deploy import checked_main_receipt, read_operator_config
from publish_release_wait import read_mount_status
from queue_provenance import event_time, full_hash, SHA256
from release_observation import _web_release, eligible, project
from release_plan import file_hash, release_lock, write_json
from tasks_release_info import METADATA_NAME


def _authorize(config, path, pin):
    if (not path or read_operator_config(path) != config or config.get("release_observations")
            or not Path(pin["path"]).is_absolute()):
        raise ValueError("The deployment trial was revoked or mixed with general reporting.")
    grant = _private_json(Path(pin["path"]), expected_sha256=full_hash(pin, "sha256", SHA256))
    start, end = (datetime.fromisoformat(event_time({"at": grant[k]})) for k in ("starts_at", "expires_at"))
    if (not start <= datetime.now(timezone.utc) < end or grant["repo"] != config["github"]["repo"]
            or not re.fullmatch("[0-9a-f]{32}", grant["grant_id"])):
        raise ValueError("The deployment trial is not open.")
    return grant


def _check_roster(config, records, grant):
    approved = grant["recipients"]
    if (not isinstance(approved, list) or len(approved) not in (17, 18)
            or not all(isinstance(x, str) and x for x in approved) or len(set(approved)) != len(approved)):
        raise ValueError("Require the complete approved board roster.")
    if "notification_worker" in config:
        if "release_observation_worker" in config:
            raise ValueError("Choose a single sender.")
        plan = config["notification_worker"]
    else:
        pin = config["release_observation_worker"]
        plan = _private_json(Path(pin["plan"]), expected_sha256=full_hash(pin, "sha256", SHA256))
    read_roster = partial(_read_roster, records, grant)
    read_roster(Path(plan["scope_config"]), expected_sha256=full_hash(grant, "scope_sha256", SHA256))
    read_roster(Path(plan["status"]))
    return plan, read_roster


def _read_roster(records, grant, path, **kwargs):
    """Invalidate on the snapshot used by the verifier, even if the next read recovers."""
    invalid = records / f"invalid-trial-{grant['grant_id']}.json"
    if invalid.exists():
        raise ValueError("Replace the invalidated grant.")
    try:
        snapshot = _private_json(path, **kwargs)
        expected = {(None, key) for key in grant["recipients"]}
        if _roster(snapshot["scopes"], board_wide=True) != expected:
            raise ValueError("Roster membership changed.")
        return snapshot
    except (OSError, ValueError, TypeError, KeyError):
        write_json(invalid, {"reason": "roster changed"})
        raise


def _sender(config, path, layout, plan, grant, outcome, read_roster, records):
    def invalidate():
        write_json(records / f"invalid-trial-{grant['grant_id']}.json", {"reason": "sender binding changed"})

    approved = grant["recipients"]
    managed = None
    if "notification_worker" in config:
        if not schedule_args(config, layout):
            raise ValueError("The managed trial requires scheduling.")
        unit = plan
        props = worker.service(unit["unit"])
        plan = {key: unit[key] for key in ("unit", "status", "scope_config")}
        plan.update(managed=True, approved_roster=grant["approved_roster"],
                    enrolled=len(approved), commit=grant["commit"], manifest=outcome["candidate"],
                    directory=str(layout.releases / outcome["candidate"]), scope_sha256=grant["scope_sha256"],
                    pid=int(props["MainPID"]), start_us=int(props["ExecMainStartTimestampMonotonic"]),
                    invocation_id=props["InvocationID"], max_status_seconds=60, max_scope_seconds=90)
        managed = worker.managed_evidence(config, layout, plan, path, SimpleNamespace(**plan),
                                          read_roster=read_roster)
    if (plan["scope_sha256"] != grant["scope_sha256"] or plan["enrolled"] != len(approved)
            or not worker.worker_matches(config, layout, plan, after=datetime.fromisoformat(outcome["at"]),
                                         managed=managed, read_roster=read_roster, on_binding_change=invalidate)):
        raise ValueError("Wait for every approved sender to complete a fresh tick.")


def _recorded(database, grant):
    # The delivery key and the Ready transition commit in the same transaction.
    key = f"release:{grant['generation']}:deployed:{grant['commit']}:release-main-{grant['commit']}"
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
            return db.execute("SELECT 1 FROM extension_deliveries WHERE task_id=? AND source_id=? AND observation=?",
                              (grant["task_id"], grant["source_id"], key)).fetchone() is not None
    except sqlite3.Error as exc:
        raise ValueError("Cannot reconcile the deployment receipt.") from exc


def observe_trial(config, path, layout, records, active, queue):
    """Use the immutable checked receipt as pending input, never the shared mutable slot."""
    with release_lock(layout) as release:
        pin = config["deployment_trial"]
        grant = _authorize(config, path, pin)
        if _recorded(layout.database, grant):
            return
        plan, read_roster = _check_roster(config, records, grant)
        if active != grant["commit"]:
            return
        if (records / "pending-deployment-observation.json").exists():
            raise ValueError("Reconcile the earlier pending observation before a trial.")
        checked = _private_json(records / f"{active}.json")
        gate = checked["github"]
        tip = gate["main_tip"]
        selection = eligible(gate, main_tip=tip, candidates=[tip, active])
        outcome = _private_json(checked_main_receipt(config, active))
        metadata = _private_json(layout.releases / METADATA_NAME)
        if (selection["repo"] != grant["repo"] or selection["commit"] != active
                or selection["attempt"] != grant["attempt"] or checked["build"]["commit"] != active
                or checked["build"]["candidate"] != outcome["candidate"]
                or outcome["release_id"] != f"release-main-{active}"
                or datetime.fromisoformat(outcome["at"]) <= datetime.fromisoformat(grant["starts_at"])
                or layout.current.resolve(strict=True) != layout.releases / outcome["candidate"]
                or file_hash(layout.current / "SHA256SUMS") != outcome["candidate"]):
            raise ValueError("The selected deployment differs from the trial.")
        try:
            served, health = read_mount_status(config["mount"].rstrip("/"))
            item = _web_release(selection, outcome, metadata, served, health)
            _sender(config, path, layout, plan, grant, outcome, read_roster, records)
        finally:
            # A failed sender check may itself be the first evidence of drift.
            _check_roster(config, records, grant)
        if _authorize(config, path, pin) != grant:
            raise ValueError("The trial or approved roster changed.")
        trial = {k: grant[k] for k in ("task_id", "source_id", "generation", "expires_at", "grant_id")}
        project(config, layout, records, dict(item, ancestors=[], trial=trial), locks=(queue, release))
