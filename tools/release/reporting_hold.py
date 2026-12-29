"""Attended reporting cutover. Never release a hold because a clock elapsed."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess

from local_queue import queue_lock
from operator_deploy import deployment_layout, read_operator_config, require_operator
from release_plan import file_hash, hold_path, release_lock, write_json
from release_slots import ReleaseSlots
from select_fallback import Pin, check_journals, check_writer, checked_release


def inventory(layout, converted=False):
    from release_storage import reporting_state

    return reporting_state(layout, converted)["inventory"]


def inventory_on(db, converted=False):
    """Validate a frozen inventory in the caller's existing transaction."""
    return reporting_snapshot(db, converted)["inventory"]


def reporting_snapshot(db, converted=None):
    """Resolve cutover status and verify all maps in the same read snapshot."""
    old = dict(db.execute("SELECT key,value FROM board_settings WHERE key LIKE 'reporting-lines:%'"))
    active = dict(db.execute("SELECT key,value FROM board_settings WHERE key IN "
                             "('reporting-lines','reporting-lines-before-cutover')"))
    if converted is None:
        converted = "reporting-lines" in active
    if converted:
        if old or len(active) != 2:
            raise ValueError("Require a completed reporting conversion.")
        old = json.loads(active["reporting-lines-before-cutover"])
    elif active:
        raise ValueError("Require the original project reporting maps.")
    kinds = dict(db.execute("SELECT ledger_key,kind FROM board_principals"))
    links = {}
    if not isinstance(old, dict):
        raise ValueError("Require a complete backup map.")
    for raw in old.values():
        entries = json.loads(raw)
        if not isinstance(entries, dict):
            raise ValueError("Require a reporting map.")
        for agent, manager in entries.items():
            if manager is None:
                continue
            if (kinds.get(agent) != "agent" or not isinstance(manager, str) or kinds.get(manager) != "human"
                    or links.setdefault(agent, manager) != manager):
                raise ValueError("Resolve reporting conflicts before cutover.")
    if converted and json.loads(active["reporting-lines"]) != links:
        raise ValueError("Converted reporting assignments differ from the frozen inventory.")
    digest = sha256(json.dumps(old, sort_keys=True).encode()).hexdigest()
    return {"inventory": digest, "converted": converted}


def drained(config):
    queue = Path(config["queue"])
    results = queue / "results"
    if any(not (results / job.name).with_suffix(".recorded").is_file() for job in queue.glob("*.json")):
        raise ValueError("Drain pending jobs before changing the reporting hold.")
    if any(not marker.with_suffix(".json").is_file() for marker in results.glob("*.activation")):
        raise ValueError("Reconcile incomplete activation journals first.")
    check_journals(config)


def control(config, action, *, pair=None, expires=None, expected=None):
    require_operator(config)
    layout = deployment_layout(config)
    records = Path(config["ci_state"]) / "hosted-deployments"
    path = hold_path(layout)
    with queue_lock(records), queue_lock(Path(config["queue"])), release_lock(layout):
        if action == "status" and not path.exists():
            return {"status": "inactive"}
        if action != "status":
            drained(config)
        slots = ReleaseSlots(config["slots"], layout.database)
        revision = check_writer(layout)
        if action == "arm":
            if path.exists() or not expires or expires.tzinfo is None or expires <= datetime.now(timezone.utc):
                raise ValueError("Require an unheld pair and a future deadline with offset.")
            source, fallback = pair
            if ({p.port for p in pair} != set(slots.units) or source.manifest == fallback.manifest
                    or source.pid == fallback.pid):
                raise ValueError("Require two distinct running slot pins.")
            for pin in pair:
                _, result = checked_release(config, records, layout, slots, pin, revision)
                if pin == source and result["base"] != fallback.manifest:
                    raise ValueError("Require the recorded predecessor.")
                directory = layout.releases / pin.manifest
                slots.verify(pin.port, directory)
                if slots.pinned_pid(pin.port, directory) != pin.pid:
                    raise ValueError("Refresh both running slot pins.")
            data = {"pair": [vars(pin) for pin in pair], "expires": expires.isoformat()}
        else:
            if action != "status" and (action not in ("cancel", "release") or not expected or file_hash(path) != expected):
                raise ValueError("Require the independently checked hold digest.")
            data = json.loads(path.read_text())
            pair = [Pin(**entry) for entry in data["pair"]]
        source = pair[0]
        if (slots.selected() != source.port or layout.current.resolve(strict=True) != layout.releases / source.manifest
                or any(slots.units[p.port] != p.unit or slots._release_file(p.port).read_text() != p.manifest + "\n"
                       for p in pair)):
            raise ValueError("Reconcile the selector, release and slot pins.")
        info = layout.database.stat()
        from release_storage import reporting_state

        snapshot = reporting_state(layout, None if action == "status" else action == "release")
        binding = dict(ledger=str(layout.database), device=info.st_dev, inode=info.st_ino,
                       revision=revision, inventory=snapshot["inventory"])
        if action == "arm":
            write_json(path, {**data, **binding})
            return {"status": "held", "digest": file_hash(path)}
        if any(data[key] != value for key, value in binding.items()):
            raise ValueError("Ledger or reporting inventory changed. Retain the hold.")
        if action == "status":
            expired = datetime.fromisoformat(data["expires"]) <= datetime.now(timezone.utc)
            return {**data, "status": "expired-held" if expired else "held", "digest": file_hash(path),
                    "converted": snapshot["converted"]}
        path.unlink()
        return {"status": "inactive", "action": action}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    commands = parser.add_subparsers(dest="action", required=True)
    arm = commands.add_parser("arm")
    for name in ("source", "fallback"):
        arm.add_argument("--" + name, nargs=5, required=True, metavar=("COMMIT", "MANIFEST", "PORT", "UNIT", "PID"))
    arm.add_argument("--expires", type=datetime.fromisoformat, required=True)
    commands.add_parser("status")
    for name in ("release", "cancel"):
        commands.add_parser(name).add_argument("--expected", required=True)
    args = parser.parse_args()
    try:
        pair = [Pin.parse(args.source), Pin.parse(args.fallback)] if args.action == "arm" else None
        result = control(read_operator_config(args.config), args.action, pair=pair,
                         expires=getattr(args, "expires", None), expected=getattr(args, "expected", None))
    except (ValueError, KeyError, OSError, sqlite3.Error, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Reporting cutover: {error}\n")
    print(json.dumps(result))
    return int(result["status"] == "expired-held")


if __name__ == "__main__":
    raise SystemExit(main())
