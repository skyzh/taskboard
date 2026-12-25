"""Validate request fields shared by Taskboard HTTP and signed actions."""

from datetime import date, datetime, timezone
import json
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, available_timezones

from taskboard_client.work import ACTIVITY_TECHNICAL, is_activity_headline
import tasks_core as ledger
from tasks_github import linked_source
from tasks_queries import PACIFIC

TIME_ZONE_NAMES = available_timezones() - {"localtime"}


class RequestError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


ADVISORY_REASONS = {
    "force": ("force_reason", "Explain why acting on this advisory is necessary."),
    "force_text": ("force_text_reason", "Explain why the full draft is needed."),
    "confirm_long_park": ("confirm_long_park_reason", "Explain why the later revisit is needed."),
    "force_delivery": ("force_delivery_reason", "Explain why the request should be sent despite the delivery warning."),
    "force_without_assessment": ("force_without_assessment_reason", "Explain why completing without an assessment is necessary."),
}


class AdvisoryReasonRequired(RequestError):
    def __init__(self, override):
        self.override = override
        self.reason_field = ADVISORY_REASONS[override][0]
        super().__init__(f"Provide a nonblank {self.reason_field} with {override}=true.")


def advisory_reason_fields(fields):
    return {
        reason: f"Required for agents using {flag}=true. {guidance}"
        for flag, (reason, guidance) in ADVISORY_REASONS.items()
        if flag != "force" and flag in fields
    }


def validate_advisory_reasons(data, actor):
    """Check each agent confirmation independently, without storing its explanation."""
    for flag, (reason, _) in ADVISORY_REASONS.items():
        if flag == "force":
            continue  # Existing workflow and peer-content overrides keep their audit reason.
        confirmed = data.get(flag) is True or (
            isinstance(data.get(flag), str) and data[flag].lower() == "true"
        )
        if reason in data and not confirmed:
            raise RequestError(f"Use {flag}=true when supplying {reason}.")
        if confirmed and actor is not None and actor["kind"] == "agent":
            value = data.get(reason)
            if not isinstance(value, str) or not value.strip():
                raise AdvisoryReasonRequired(flag)
        data.pop(reason, None)
    return data


def action_feedback(level, code, message, *, field=None, override=None, reasoned=False):
    item = {"level": level, "code": code, "message": message}
    if field is not None:
        item["field"] = field
    if override is not None:
        item["override"] = override
    if reasoned:
        reason, guidance = ADVISORY_REASONS[override]
        item["reason_field"] = reason
        item["retry_example"] = {override: True, reason: guidance}
    return [item]


ACTION_ERROR_CODES = {
    400: "INVALID_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    409: "CONFLICT",
    413: "REQUEST_TOO_LARGE",
    422: "INVALID_REQUEST",
}


def force_text(data):
    value = data.get("force_text", False)
    if value is True or value == "true":
        return True
    if value is False or value == "false":
        return False
    raise RequestError("force_text must be true or false.")


def force_delivery(data):
    value = data.get("force_delivery", False)
    if value is True or value == "true":
        return True
    if value is False or value == "false":
        return False
    raise RequestError("force_delivery must be true or false.")


def integer(value, field, *, maximum=2**63 - 1):
    try:
        if type(value) is int:
            number = value
        elif isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 19:
            number = int(value)
        else:
            raise ValueError
        if 1 <= number <= maximum:
            return number
    except ValueError:
        pass
    raise RequestError(f"{field} must be an integer from 1 to {maximum}.")


def record_id(value, prefix, field):
    if isinstance(value, str):
        value = value.upper().removeprefix(prefix)
    return integer(value, field)


def page_args(data, cursor="before", default=20):
    return {
        "limit": integer(data.get("limit", default), "limit", maximum=100),
        "before": integer(data[cursor], cursor) if cursor in data else None,
    }


def queue_page_args(data, state, *, ready_order_at=None):
    order = data.get("order")
    if order is None:
        return page_args(data)
    if order == "completed" and state == "done":
        before = None
        if cursor := text(data, "before", optional=True, maximum=55):
            stamp, separator, event_id = cursor.partition("|")
            try:
                if not separator or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?", stamp):
                    raise ValueError
                datetime.fromisoformat(stamp)
                before = stamp, integer(event_id, "before")
            except ValueError:
                raise RequestError("Use the cursor from the previous completion-ordered page.") from None
        return {"limit": integer(data.get("limit", 20), "limit", maximum=100), "before": before, "completion_order": True}
    if order == "completed":
        raise RequestError("Completion ordering is only available for Done tasks.")
    if order != "priority" or state != "ready":
        raise RequestError("Priority ordering is only available for Ready tasks.")
    before = None
    if "before" in data:
        cursor = str(data["before"])
        if ready_order_at is not None and cursor.startswith("ready1:"):
            from tasks_queries import decode_ready_order_cursor

            try:
                ready_order_at, before = decode_ready_order_cursor(cursor)
            except ValueError:
                raise RequestError("Use the cursor from the previous priority-ordered page.") from None
            return {
                "limit": integer(data.get("limit", 20), "limit", maximum=100),
                "before": before, "priority_order": True, "ready_order_at": ready_order_at,
            }
        priority, separator, event_id = cursor.partition(":")
        if not separator or priority not in ledger.PRIORITIES:
            raise RequestError("Use the cursor from the previous priority-ordered page.")
        before = (priority, integer(event_id, "before"))
    return {
        "limit": integer(data.get("limit", 20), "limit", maximum=100),
        "before": before,
        "priority_order": True,
        **({"ready_order_at": ready_order_at} if before is None and ready_order_at is not None else {}),
    }


def ordered_feed_cursor(data, sources, label, *, priorities=()):
    value = text(data, "before", optional=True, maximum=85)
    if value is None:
        return None
    try:
        at, source, identifier, *priority = json.loads(value)
        if source not in sources or type(identifier) is not int:
            raise ValueError
        if len(priority) == 2 and priority[0] in priorities:
            if date.fromisoformat(priority[1]).isoformat() != priority[1]:
                raise ValueError
        elif priority and (len(priority) != 1 or priority[0] not in priorities):
            raise ValueError
        stamp = datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ")
        if stamp.strftime("%Y-%m-%dT%H:%M:%SZ") != at:
            raise ValueError
        return at, source, integer(identifier, "cursor ID"), *priority
    except (TypeError, ValueError):
        raise RequestError(f"Provide a cursor returned by {label}.") from None


def day_arg(data, name):
    value = data.get(name)
    if value is None:
        return None
    try:
        day = date.fromisoformat(value)
        if day != date.max and day.isoformat() == value:
            return day
    except (TypeError, ValueError):
        pass
    raise RequestError(f"Provide {name} as a date in YYYY-MM-DD format.")


def time_zone_arg(data):
    name = data.get("time_zone")
    if name is None:
        return PACIFIC
    if name not in TIME_ZONE_NAMES:
        raise RequestError("Provide time_zone as an IANA time zone name, such as America/Los_Angeles or UTC.")
    return ZoneInfo(name)


def reminder_date(data):
    if "date" not in data:
        raise RequestError("Provide a date or clear the reminder.")
    day = day_arg(data, "date")
    return day.isoformat() if day is not None else None


def local_defer_time(data):
    value = text(data, "at", maximum=19)
    zone = time_zone_arg({"time_zone": text(data, "time_zone", maximum=80)})
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2})?", value):
            raise ValueError
        local = datetime.fromisoformat(value)
        candidates = {}
        for fold in (0, 1):
            aware = local.replace(tzinfo=zone, fold=fold)
            instant = aware.astimezone(timezone.utc)
            if instant.astimezone(zone).replace(tzinfo=None) == local:
                candidates[instant] = aware
    except (ValueError, OverflowError):
        raise RequestError("Provide a local date and time.") from None
    if len(candidates) != 1:
        raise RequestError("Choose an unambiguous local time or use the CLI with a UTC offset.")
    return next(iter(candidates.values())).isoformat(timespec="seconds")


INBOX_REMINDER_VALUE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)?"


def inbox_reminder(data):
    if set(data) == {"date"}:
        return reminder_date(data)
    if set(data) == {"at", "time_zone"}:
        return ledger.normalize_eta(local_defer_time(data))
    if set(data) == {"at"}:
        at = text(data, "at", maximum=20)
        if len(at) == 20 and re.fullmatch(INBOX_REMINDER_VALUE, at):
            try:
                return ledger.normalize_eta(at)
            except ValueError:
                pass
    raise RequestError("Provide a date, an exact UTC time, or a local time with its time zone.")


def text(data, field, *, optional=False, maximum=4000, strip=True):
    value = data.get(field)
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip() or (maximum is not None and len(value) > maximum):
        limit = f" up to {maximum} characters" if maximum is not None else ""
        raise RequestError(f"Provide {field} as text{limit}.")
    return value.strip() if strip else value


def writing_text(data, field, *, optional=False, recommendation=ledger.TEXT_RECOMMENDATION):
    value = text(data, field, optional=optional, maximum=None, strip=False)
    if value is not None:
        ledger.check_text_length(field, value, force_text=force_text(data), recommendation=recommendation)
        return value.strip()


def shared_ticket_search(data):
    search = text(data, "q", maximum=400)
    try:
        _, canonical_url = linked_source(search)
    except ValueError:
        return {"search": text(data, "q", maximum=160)}
    return {"github_url": canonical_url}


def activity_details(note, details):
    try:
        return ledger.activity_details(note, details)
    except ValueError as error:
        raise RequestError(str(error)) from error


def activity_text(data, command, *, recommendation=ledger.TEXT_RECOMMENDATION, confirm_note_length=True,
                  auto_headline=False):
    note = (text(data, "note", maximum=None) if command == "log" or not confirm_note_length
            else writing_text(data, "note", recommendation=recommendation))
    if "details" in data:
        if command not in ledger.STRUCTURED_ACTIVITY:
            raise RequestError("This action does not take Activity details.")
        return {"note": note, "details": activity_details(note, data["details"])}
    # Replay-sensitive writes compare omitted details with the original payload.
    if auto_headline and is_activity_headline(note) and not ACTIVITY_TECHNICAL.search(note):
        return {"note": note, "details": ""}
    return {"note": note}


def status_arg(data):
    state = text(data, "state", optional=True, maximum=30)
    if state is not None and state not in ledger.STATES:
        raise RequestError("Choose a valid task state.")
    return state


def array_arg(data, field, maximum=20):
    if field not in data:
        return []
    try:
        items = json.loads(text(data, field))
    except ValueError as error:
        raise RequestError(f"{field} must be a JSON array.") from error
    if not isinstance(items, list) or len(items) > maximum:
        raise RequestError(f"Provide up to {maximum} items in {field}.")
    return items


def one_link(data):
    url = text(data, "url", optional=True, maximum=2000)
    if url is None:
        return []
    try:
        parts = urlsplit(url)
    except ValueError as error:
        raise RequestError("Shared evidence requires a web URL.") from error
    if parts.scheme not in ("https", "http") or not parts.hostname or parts.username is not None:
        raise RequestError("Shared evidence requires a web URL.")
    return [(text(data, "label", optional=True, maximum=160) or "Evidence", url)]
