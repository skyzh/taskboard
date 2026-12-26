"""Optional participant history for directed Questions, separate from Activity."""

from tasks_capacity import read, store
from taskboard_server.request_fields import RequestError


def trace(db, project, identifier):
    return read(db, f"question_trace:{project}:{identifier}", [])


def append(db, settings, project, identifier, change, actor, at, *, links=None, reason=None):
    policy = settings.get(project)
    if policy is None:
        if reason is not None:
            raise RequestError("Private withdrawal reasons are disabled for this project.")
        return
    items = trace(db, project, identifier)
    if change != "sent" and not items:
        if reason is not None:
            raise RequestError("This request has no private history.")
        return
    item = {"change": change, "actor": actor, "at": at}
    if change == "sent":
        checker = policy.get("checker")
        if checker and links and not checker(actor, tuple(map(tuple, links))):
            raise RequestError("The configured evidence checker did not accept this link.")
        item["links"] = links
    if change == "withdrawn":
        if policy.get("require_reason") and not reason:
            raise RequestError("Give a private withdrawal reason for this Question.")
        if reason:
            item["reason"] = reason
    store(db, f"question_trace:{project}:{identifier}", [*items, item])
