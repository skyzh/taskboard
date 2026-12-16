"""Shared project Highlights layouts. Resolve references against the current project on each read."""

import json

from taskboard_server.request_fields import RequestError, text
import tasks_core as ledger
import tasks_projects as projects


def load(db, project):
    row = db.execute("SELECT value FROM board_settings WHERE key = ?", (f"highlights:{project}",)).fetchone()
    return json.loads(row["value"]) if row else {"revision": 0, "blocks": []}


def available(db, project, directory, block):
    if "dri" in block:
        return block["dri"] in directory
    if "dri_group" in block:
        group = block["dri_group"]
        return group == "team" or (group.startswith("reports:") and group[8:] in directory)
    if "ticket" in block:
        try:
            prefix, number = projects.identifier(block["ticket"])
        except ValueError:
            return False
        if prefix != project or block["ticket"] != f"{project}-{number}":
            return False
        row = projects.find_reference(db, project, number, migrated=True, aliases=False)
        return row is not None and bool(ledger.task_goal_kind(db, row["id"])) == (block["type"] == "goal")
    return True


def visible(db, project, directory, block):
    if available(db, project, directory, block):
        return block
    return {**{key: block[key] for key in ("id", "type", "width")}, "unavailable": True}


def validate(db, project, directory, previous, data):
    revision = data.get("revision")
    if type(revision) is not int or revision < 0:
        raise RequestError("Send the saved Highlights revision.")
    if revision != previous["revision"]:
        raise RequestError("Highlights changed. Reload the board before saving.", 409)
    blocks = data.get("blocks")
    if not isinstance(blocks, list) or len(blocks) > 100:
        raise RequestError("Provide an ordered list of up to 100 Highlights blocks.")
    existing = {item["id"]: item for item in previous["blocks"]}
    result = {}
    for item in blocks:
        if not isinstance(item, dict):
            raise RequestError("Provide a Highlights block object.")
        key = text(item, "id", maximum=100)
        kind = text(item, "type", maximum=20)
        width = item.get("width")
        if key in result or type(width) is not int or width not in (1, 2, 3):
            raise RequestError("Use distinct block IDs and widths of 1, 2 or 3.")
        block = {"id": key, "type": kind, "width": width}
        if item.get("unavailable") is True:
            saved = existing.get(key)
            if not saved or saved["type"] != kind or set(item) != block.keys() | {"unavailable"}:
                raise RequestError("Retain the original unavailable block or remove it.")
            result[key] = {**saved, "width": width}
            continue
        if kind in ("title", "text"):
            block["text"] = text(item, "text", maximum=200 if kind == "title" else 4000, strip=False)
        elif kind in ("intro", "recent"):
            block["dri"] = text(item, "dri", maximum=160)
        elif kind in ("goal", "ticket"):
            block["ticket"] = text(item, "ticket", maximum=28).upper()
        elif kind in ("work", "goals"):
            if "dri" in item:
                block["dri"] = text(item, "dri", maximum=160)
            elif "dri_group" in item:
                block["dri_group"] = text(item, "dri_group", maximum=168)
        else:
            raise RequestError("Choose a supported Highlights block type.")
        if item.keys() != block.keys() or not available(db, project, directory, block):
            raise RequestError("Choose valid fields and a visible target in this project.")
        result[key] = block
    return {"revision": revision + 1, "blocks": list(result.values())}
