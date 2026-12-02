"""Normalize the metadata and identity of a bounded Jira changelog page."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ChangelogEvent:
    event_id: str
    created: str
    changes: tuple[dict, ...]


def _jira_id(value):
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
        raise ValueError("Expected a Jira issue or changelog ID.")
    return value


def _change(item):
    if not isinstance(item, dict):
        raise ValueError("Expected a Jira changelog item.")
    name, kind = item.get("field"), item.get("fieldtype")
    if not isinstance(name, str) or not name.strip() or kind not in ("jira", "custom"):
        raise ValueError("Expected identified Jira field metadata.")
    normalized = {"field": name, "fieldtype": kind}
    field_id = item.get("fieldId")
    if isinstance(field_id, str) and field_id.strip():
        normalized["fieldId"] = field_id
    elif (kind, name) != ("jira", "Link") or field_id not in (None, ""):
        raise ValueError("Missing or invalid Jira changelog field ID.")
    for key in ("from", "fromString", "to", "toString"):
        if key in item:
            value = item[key]
            if value is not None and not isinstance(value, str):
                raise ValueError("Expected a Jira changelog value or null.")
            normalized[key] = value
    return normalized


def changelog_events(issue_id, histories, *, max_events):
    """Keep Jira's issue and history IDs independent of optional field metadata."""
    issue = _jira_id(issue_id)
    if type(max_events) is not int or max_events < 1:
        raise ValueError("Choose a positive Jira changelog event limit.")
    if not isinstance(histories, list) or len(histories) > max_events:
        raise ValueError("The Jira changelog page exceeded its event limit or is malformed.")

    events = []
    for history in histories:
        if not isinstance(history, dict) or not isinstance(history.get("items"), list) or not history["items"]:
            raise ValueError("Expected a Jira history with changelog items.")
        identifier = _jira_id(history.get("id"))
        created = history.get("created")
        if not isinstance(created, str) or not created.strip():
            raise ValueError("Expected a Jira changelog timestamp.")
        events.append(ChangelogEvent(
            f"issue:{issue}:history:{identifier}", created, tuple(_change(item) for item in history["items"]),
        ))
    return tuple(events)
