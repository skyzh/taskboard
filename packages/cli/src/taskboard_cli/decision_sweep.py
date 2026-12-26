"""Review signed Decision and answer search hits one page at a time."""

from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from taskboard_client.references import MAX_ID


def cursor_id(cursor):
    if cursor is None:
        return MAX_ID + 1
    if isinstance(cursor, str) and re.fullmatch(r"[1-9][0-9]{0,18}:activity", cursor):
        number = int(cursor.split(":")[0])
        if number <= MAX_ID:
            return number
    raise ValueError("Use the Activity cursor returned by decision-sweep.")


def load_progress(path, scope):
    if path.is_symlink():
        raise ValueError("Choose a regular decision sweep progress file.")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > 1024:
        raise ValueError("Invalid decision sweep progress file.")
    state = json.loads(path.read_bytes())
    if not isinstance(state, dict) or state.get("scope") != scope:
        raise ValueError("Use a progress file for this board, actor and project.")
    if (set(state) != {"scope", "next_cursor", "reviewed", "complete"}
            or type(state["reviewed"]) is not int or state["reviewed"] < 0
            or state["complete"] is not (state["next_cursor"] is None)):
        raise ValueError("Invalid decision sweep progress file.")
    cursor_id(state["next_cursor"])
    return state


def save_progress(path, previous, state):
    # Never truncate a checkpoint on a failed read or interrupted write.
    with TemporaryDirectory(dir=path.parent) as folder:
        staged = Path(folder) / "progress"
        staged.touch(mode=0o600)
        staged.write_text(json.dumps(state), encoding="utf-8")
        if previous is None:
            path.hardlink_to(staged)
        elif load_progress(path, state["scope"]) == previous:
            staged.replace(path)
        else:
            raise ValueError("Decision sweep progress changed during the read. Retry with the current file.")


def sweep(board, context, args, *, emit=None):
    if not 1 <= args.limit <= 100:
        raise ValueError("Use a page size from 1 to 100.")
    if args.progress_file and args.before is not None:
        raise ValueError("Use --before only with --audit. The progress file supplies the saved cursor.")
    identity = ["decision-sweep-v1", context["board"], context["actor"]["id"], args.project]
    scope = sha256(json.dumps(identity).encode()).hexdigest()
    path = args.progress_file
    previous = load_progress(path, scope) if path else None
    before = previous["next_cursor"] if previous else args.before
    reviewed = previous["reviewed"] if previous else 0
    if previous and previous["complete"]:
        result = {"items": [], "next_cursor": None, "reviewed": reviewed, "complete": True}
        if emit:
            emit(result)
        return result

    # The signed decision filter already includes answers. Querying answers
    # separately would duplicate them and split the ordering across two cursors.
    fields = {"project": args.project, "type": "activity", "activity_type": "decision", "limit": args.limit}
    upper = cursor_id(before)
    if before is not None:
        fields["before"] = before
    page = board.invoke("search-results", fields)
    items, cursor = page["items"], page["next_cursor"]
    if not isinstance(items, list) or len(items) > args.limit:
        raise ValueError("Unexpected decision sweep page size.")
    for item in items:
        if (not isinstance(item, dict) or item.get("project") != args.project or item.get("type") != "activity"
                or item.get("action") not in ("log", "decide") or type(item.get("id")) is not int
                or not 0 < item["id"] < upper):
            raise ValueError("Expected descending Decision and answer events from the selected project.")
        upper = item["id"]
    if cursor is not None and (not items or cursor_id(cursor) != upper):
        raise ValueError("Decision sweep cursor does not match the last event.")
    progress = {"next_cursor": cursor, "reviewed": reviewed + len(items), "complete": cursor is None}
    result = {"items": items, **progress}
    if emit:
        emit(result)
    if path:
        save_progress(path, previous, {"scope": scope, **progress})
    return result
