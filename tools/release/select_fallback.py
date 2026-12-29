"""Explicitly select a running checked predecessor. Never launch or retry a slot."""

import argparse
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
import subprocess
from urllib.request import build_opener, ProxyHandler

from deploy_hosted import save_running_release
from local_queue import queue_lock
from fallback_worker import managed_evidence, worker_matches
from notification_worker import _private_json
from operator_deploy import (
    checked_main_receipt, deployment_layout, incomplete_attended_recovery, read_operator_config, require_operator,
)
from publish_release_wait import _NoRedirect
from queue_provenance import SHA256
from release_compatibility import SCHEMA
from release_plan import check_activation, release_lock, switch_current, verify_manifest
from release_slots import ReleaseSlots, _ADMISSION_HEADER
from tasks_release_info import FIELDS, METADATA_NAME


@dataclass(frozen=True)
class Pin:
    commit: str
    manifest: str
    port: int
    unit: str
    pid: int

    @classmethod
    def parse(cls, values):
        commit, manifest, port, unit, pid = values
        if not SHA256.fullmatch(manifest) or int(pid) <= 0:
            raise ValueError("Use a manifest SHA-256 and a running PID.")
        return cls(commit, manifest, int(port), unit, int(pid))


def checked_release(config, records, layout, slots, pin, retained):
    if slots.units.get(pin.port) != pin.unit:
        raise ValueError("Slot assignment changed.")
    receipt = checked_main_receipt(config, pin.commit)
    outcome = _private_json(receipt)
    evidence = _private_json(records / f"{pin.commit}.json")
    build = evidence["build"]
    matrix = evidence["compatibility"]
    if (outcome["release_id"] != receipt.stem or outcome["status"] != "released"
            or matrix["schema"] != SCHEMA or matrix["status"] != "pass"
            or matrix["candidate"] != pin.manifest or matrix["base"] != outcome["base"]
            or not SHA256.fullmatch(outcome["base"])
            or outcome["commit"] != pin.commit or build["commit"] != pin.commit
            or not outcome["active"] == outcome["candidate"] == build["candidate"] == pin.manifest
            or any(datetime.fromisoformat(at).utcoffset() != timedelta(0)
                   for at in (outcome["at"], build["built_at"]))):
        raise ValueError("Release receipts disagree.")
    release = layout.releases / pin.manifest
    required = {Path("tasks"), Path("tools/checkout.py"), Path("tools/migrate_database.py"),
                Path("packages/server/src/taskboard_server/migrate.py")}
    if release.resolve(strict=True) != release or not required.issubset(verify_manifest(release, pin.manifest)):
        raise ValueError("Use the complete verified release.")
    result = subprocess.run([slots.python, "-E", "-B", release / "tools/migrate_database.py",
                             "--db", layout.database, "check"], cwd=release,
                            check=True, capture_output=True, text=True, timeout=30)
    report = json.loads(result.stdout)
    if not report["recorded_revision"] == report["recognized_revision"] == report["target_revision"] == retained:
        raise ValueError("Each slot must recognize and retain the serving revision.")
    return evidence, outcome


def check_journals(config):
    for journal in (Path(config["queue"]) / "results").glob("release-main-*.activation"):
        marker = _private_json(journal)
        result = _private_json(journal.with_suffix(".json"))
        if (incomplete_attended_recovery(result) or result["release_id"] != journal.stem
                or any(marker[key] != result[key] for key in ("candidate", "base"))):
            raise ValueError("Reconcile the interrupted activation.")


def routed(mount, endpoint):
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    with opener.open(mount.rstrip("/") + endpoint, timeout=5) as response:
        if response.status != 200:
            raise ValueError("Unexpected mount status.")
        return json.loads(response.read(4096))


def identity(data):
    return {key: data[key] for key in FIELDS}


def observe(config, layout, slots, pair, worker, managed=None):
    # No failed probe may mask the other observations after a partial switch.
    def read(operation):
        try:
            return operation()
        except Exception:
            return None

    def direct(pin, endpoint):
        if pin.port not in slots.units:
            raise ValueError("Unknown slot.")
        credential = slots.admission.read_text().strip()
        if not credential:
            raise ValueError("Missing admission.")
        with closing(HTTPConnection("127.0.0.1", pin.port, timeout=2)) as connection:
            connection.request("GET", slots.mount_path + endpoint, headers={_ADMISSION_HEADER: credential})
            response = connection.getresponse()
            if response.status != 200:
                return False
            data = json.loads(response.read(4096))
            return data["status"] == "ok" if endpoint == "/healthz" else bool(SHA256.fullmatch(data["revision"]))

    def metadata():
        data = _private_json(layout.releases / METADATA_NAME)
        return {**identity(data), "manifest": data["manifest"]}

    def slot(pin):
        return {
            "pin": read(lambda: slots._release_file(pin.port).read_text().strip()),
            "pid": read(lambda: slots.pinned_pid(pin.port, layout.releases / pin.manifest)),
            "health": read(lambda: direct(pin, "/healthz")),
            "revision": read(lambda: direct(pin, "/api/v1/revision")),
        }

    return {
        "selector": read(slots.selected),
        "current": read(lambda: str(layout.current.resolve(strict=True))),
        "metadata": read(metadata),
        "slots": {str(pin.port): slot(pin) for pin in pair},
        "health": read(lambda: routed(config["mount"], "/healthz")["status"] == "ok"),
        "revision": read(lambda: bool(SHA256.fullmatch(routed(config["mount"], "/api/v1/revision")["revision"]))),
        "release": read(lambda: identity(routed(config["mount"], "/api/v1/release"))),
        "worker": read(lambda: worker_matches(config, layout, worker, managed=managed)),
    }


def consistent(state, layout, pair, pin, receipt):
    evidence, outcome = receipt
    expected = {"commit": pin.commit, "built_at": evidence["build"]["built_at"], "deployed_at": outcome["at"]}
    return (state["selector"] == pin.port and state["current"] == str(layout.releases / pin.manifest)
            and state["metadata"] == {**expected, "manifest": pin.manifest}
            and state["release"] == expected and state["health"] and state["revision"]
            and state["worker"] is True
            and all(state["slots"][str(p.port)] == {"pid": p.pid, "pin": p.manifest, "health": True, "revision": True}
                    for p in pair))


def check_writer(layout):
    with closing(sqlite3.connect(layout.database.as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("SELECT version_num FROM taskboard_schema_revision").fetchall()
        db.rollback()
    supported = ("0020_release_watches", "0021_reference_lookup", "0022_wake_audit",
                 "0023_release_lookup", "0024_request_tags", "0025_ticket_creates", "0026_summary_owner",
                 "0027_requester_reviews", "0028_drop_create_receipts")
    if len(rows) != 1 or rows[0][0] not in supported:
        raise ValueError("Unsupported retained ledger revision.")
    return rows[0][0]


def select(config, source, target, plan_path, config_path):
    require_operator(config)
    layout = deployment_layout(config)
    slots = ReleaseSlots(config["slots"], layout.database)
    if slots.development_fix_forward:
        raise ValueError("Deploy a checked correction on the development server.")
    if {source.port, target.port} != set(slots.units):
        raise ValueError("Use the configured pair of ports.")
    records = Path(config["ci_state"]) / "hosted-deployments"
    pair = source, target
    worker = managed = None
    stage = "worker_plan"
    with queue_lock(records), release_lock(layout):
        check_activation(layout)
        try:
            worker = _private_json(plan_path)
            stage = "preflight"
            if (not layout.current.is_symlink() or config.get("release_observations")
                    or source.pid == target.pid or source.manifest == target.manifest or source.commit == target.commit):
                raise ValueError("Require distinct slots and reporting off.")
            check_journals(config)
            stage = "writer"
            retained = check_writer(layout)
            stage = "receipts_and_ledger"
            before, after = [checked_release(config, records, layout, slots, pin, retained) for pin in pair]
            if before[1]["base"] != target.manifest:
                raise ValueError("Fallback is not the recorded predecessor.")
            stage = "source"
            managed = managed_evidence(config, layout, worker, config_path, source)
            if not consistent(observe(config, layout, slots, pair, worker, managed), layout, pair, source, before):
                raise ValueError("Reconcile the source and worker before switching.")
            stage = "writer"
            if check_writer(layout) != retained:
                raise ValueError("The retained ledger revision changed during selection.")
            stage = "selector"
            slots.select(target.port)
            stage = "pointer"
            switch_current(layout.current, layout.releases / target.manifest)
            stage = "metadata"
            save_running_release(layout, *after)
        except Exception as error:
            switched = stage in ("selector", "pointer", "metadata")
            return {"status": "partial" if switched else "failed",
                    "stage": stage, "error": type(error).__name__,
                    "observed": observe(config, layout, slots, pair, worker, managed)}
        state = observe(config, layout, slots, pair, worker, managed)
        return {"status": "selected" if consistent(state, layout, pair, target, after) else "partial",
                "stage": "verify", "observed": state}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--worker-plan", required=True, type=Path)
    for name in ("--source", "--fallback"):
        parser.add_argument(name, required=True, nargs=5, metavar=("COMMIT", "MANIFEST", "PORT", "UNIT", "PID"))
    args = parser.parse_args(argv)
    try:
        result = select(read_operator_config(args.config), Pin.parse(args.source), Pin.parse(args.fallback),
                        args.worker_plan, args.config)
    except (OSError, KeyError, TypeError, ValueError) as error:
        result = {"status": "refused", "stage": "configuration_or_lock", "error": type(error).__name__}
    print(json.dumps(result))
    return 0 if result["status"] == "selected" else 1


if __name__ == "__main__":
    raise SystemExit(main())
