"""Offline candidate for one exact, deployment-only checked-main observation."""

from contextlib import closing
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
import os
import re
import sqlite3
from types import SimpleNamespace
from typing import NamedTuple
from time import monotonic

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


class Witness(NamedTuple):
    digest: str
    attempt: str
    commit: str
    candidate: str
    pid: int
    start_us: int
    invocation_id: str


class Handoff:
    """One synchronous rotation only. Never reconstruct from a receipt."""
    def __init__(self, config, path, selected, candidate):
        self.config, self.path = config, path
        self.binding = (config["deployment_trial"]["sha256"], selected["attempt"],
                        selected["commit"], candidate)
        self.first = None
        self.spent = False

    def capture(self, expected, pid, matches):
        if self.spent or self.first is not None:
            raise ValueError("Repeated candidate readiness.")
        plan = self.config["notification_worker"]
        pin = self.config["deployment_trial"]
        grant = _authorize(self.config, self.path, pin)
        if len(grant["recipients"]) != 18 or self.binding != (pin["sha256"], grant["attempt"], grant["commit"], expected):
            raise ValueError("Wrong rotation.")
        if checked_main_receipt(self.config, grant["commit"]).exists():
            raise ValueError("Cannot capture from a prior receipt.")
        if file_hash(Path(plan["scope_config"])) != grant["scope_sha256"]:
            raise ValueError("Candidate configuration changed.")
        props = worker.service(plan["unit"])
        witness = Witness(*self.binding, pid, int(props["ExecMainStartTimestampMonotonic"]),
                          props["InvocationID"])
        _identity(witness, plan["unit"])
        # A prior release can still be running. Require custody on the very
        # descriptor that supplies the first successful candidate snapshot.
        def verify(info, status):
            if not isinstance(status, dict):
                raise ValueError("Malformed candidate status.")
            if not matches(status):
                if not os.path.samestat(info, Path(plan["status"]).lstat()):
                    raise ValueError("Snapshot replaced during readiness.")
                return False
            if "worker_identity" in grant:
                required = grant["worker_identity"]
                if (not isinstance(required, dict)
                        or type(required.get("pid")) is not int
                        or type(required.get("start_us")) is not int
                        or (required["pid"], required["start_us"], required.get("invocation_id"))
                        != (witness.pid, witness.start_us, witness.invocation_id)):
                    raise ValueError("Candidate does not match the approved worker identity.")
            if (_roster(status["scopes"], board_wide=True) != {(None, r) for r in grant["recipients"]}
                    or file_hash(Path(plan["scope_config"])) != grant["scope_sha256"]):
                raise ValueError("Candidate roster changed.")
            _custody(plan, witness, info)
            if datetime.now(timezone.utc) >= datetime.fromisoformat(grant["expires_at"]):
                raise ValueError("Expired during readiness.")
            self.first = witness
            return True
        return _private_json(Path(plan["status"]), verify_snapshot=verify)

    def check_sender(self, layout, records, outcome, *, deadline):
        """Called outside locks and again after reselection under both locks."""
        pin = self.config["deployment_trial"]
        grant = _authorize(self.config, self.path, pin)
        if (datetime.fromisoformat(grant["expires_at"]) - datetime.now(timezone.utc)).total_seconds() <= 55:
            raise ValueError("Insufficient grant reserve.")
        if monotonic() >= deadline:
            raise TimeoutError("Sender deadline.")
        witness = self.require(pin, grant)
        if outcome["candidate"] != witness.candidate:
            raise ValueError("Candidate changed.")
        plan, reader = _check_roster(self.config, records, grant, witness)
        _sender(self.config, self.path, layout, plan, grant, outcome, reader, records, witness)
        if monotonic() >= deadline or datetime.now(timezone.utc) >= datetime.fromisoformat(grant["expires_at"]):
            raise TimeoutError("Expired during sender check.")

    def require(self, pin, grant):
        if self.spent or self.first is None:
            raise ValueError("Missing or spent candidate witness.")
        if self.first[:3] != (pin["sha256"], grant["attempt"], grant["commit"]):
            raise ValueError("Candidate authorization changed.")
        return self.first

    def take(self, pin, grant):
        first = self.require(pin, grant)
        self.spent = True
        return first


def _identity(pin, unit):
    props = worker.service(unit)
    if (type(pin.pid) is not int or pin.pid <= 0 or type(pin.start_us) is not int
            or pin.start_us <= 0 or not re.fullmatch("[0-9a-f]{32}", pin.invocation_id)
            or props["ActiveState"] != "active" or props["NeedDaemonReload"] != "no"
            or props["MainPID"] != str(pin.pid)
            or props["ExecMainStartTimestampMonotonic"] != str(pin.start_us)
            or props["InvocationID"] != pin.invocation_id):
        raise ValueError("The originally approved worker changed.")
    return pin


def _custody(plan, witness, info):
    key = os.major(info.st_dev), os.minor(info.st_dev), info.st_ino
    if key not in worker.held_locks(witness.pid):
        raise ValueError("Snapshot holder changed.")
    _identity(witness, plan["unit"])
    if not os.path.samestat(info, Path(plan["status"]).lstat()):
        raise ValueError("Snapshot replaced.")


def _check_roster(config, records, grant, witness=None):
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
    read_roster = partial(_read_roster, records, grant, config.get("notification_worker"), witness)
    read_roster(Path(plan["scope_config"]), expected_sha256=full_hash(grant, "scope_sha256", SHA256))
    read_roster(Path(plan["status"]))
    return plan, read_roster


def _read_roster(records, grant, managed, witness, path, **kwargs):
    """Invalidate on the snapshot used by the verifier, even if the next read recovers."""
    invalid = records / f"invalid-trial-{grant['grant_id']}.json"
    if invalid.exists():
        raise ValueError("Replace the invalidated grant.")
    try:
        if witness and managed and path == Path(managed["status"]):
            _identity(witness, managed["unit"])
            kwargs["verify_file"] = partial(_custody, managed, witness)
        snapshot = _private_json(path, **kwargs)
        expected = {(None, key) for key in grant["recipients"]}
        if _roster(snapshot["scopes"], board_wide=True) != expected:
            raise ValueError("Roster membership changed.")
        return snapshot
    except (OSError, ValueError, TypeError, KeyError):
        write_json(invalid, {"reason": "roster changed"})
        raise


def _sender(config, path, layout, plan, grant, outcome, read_roster, records, witness):
    def invalidate():
        write_json(records / f"invalid-trial-{grant['grant_id']}.json", {"reason": "sender binding changed"})

    approved = grant["recipients"]
    managed = None
    if "notification_worker" in config:
        if not schedule_args(config, layout):
            raise ValueError("The managed trial requires scheduling.")
        unit = plan
        original = _identity(witness, unit["unit"])
        plan = {key: unit[key] for key in ("unit", "status", "scope_config")}
        plan.update(managed=True, approved_roster=grant["approved_roster"],
                    enrolled=len(approved), commit=grant["commit"], manifest=outcome["candidate"],
                    directory=str(layout.releases / outcome["candidate"]), scope_sha256=grant["scope_sha256"],
                    pid=original.pid, start_us=original.start_us,
                    invocation_id=original.invocation_id, max_status_seconds=60, max_scope_seconds=90)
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


def observe_trial(config, path, layout, records, active, queue, *, handoff=None):
    """Use the immutable checked receipt as pending input, never the shared mutable slot."""
    with release_lock(layout) as release:
        pin = config["deployment_trial"]
        grant = _authorize(config, path, pin)
        if _recorded(layout.database, grant):
            return
        if active != grant["commit"]:
            _check_roster(config, records, grant)
            return
        witness = None
        if "notification_worker" in config:
            if handoff is None:
                raise ValueError("No original readiness witness.")
            witness = handoff.take(pin, grant)
        plan, read_roster = _check_roster(config, records, grant, witness)
        if (records / "pending-deployment-observation.json").exists():
            raise ValueError("Reconcile the earlier pending observation before a trial.")
        checked = _private_json(records / f"{active}.json")
        gate = checked["github"]
        tip = gate["main_tip"]
        selection = eligible(gate, main_tip=tip, candidates=[tip, active])
        outcome = _private_json(checked_main_receipt(config, active))
        metadata = _private_json(layout.releases / METADATA_NAME)
        if ((witness and witness.candidate != outcome["candidate"])
                or selection["repo"] != grant["repo"] or selection["commit"] != active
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
            _sender(config, path, layout, plan, grant, outcome, read_roster, records, witness)
            if _authorize(config, path, pin) != grant:
                raise ValueError("The trial or approved roster changed.")
        finally:
            # Include drift during final authorization and on every failed check.
            _check_roster(config, records, grant, witness)
        if witness:
            _sender(config, path, layout, plan, grant, outcome, read_roster, records, witness)
        # A later restart must not move the original successful observation.
        observed = datetime.now(timezone.utc)
        if witness:
            _identity(witness, plan["unit"])
        if datetime.now(timezone.utc) >= datetime.fromisoformat(grant["expires_at"]):
            raise ValueError("Trial expired during final roster verification.")
        trial = {k: grant[k] for k in ("task_id", "source_id", "generation", "expires_at", "grant_id")}
        item.update(ancestors=[], trial=trial, observed_at=observed.isoformat().replace("+00:00", "Z"))
        project(config, layout, records, item, locks=(queue, release))
