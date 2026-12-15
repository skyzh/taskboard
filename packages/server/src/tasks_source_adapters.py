"""Validate source conditions and normalize observations from trusted project watchers."""

from dataclasses import asdict
from datetime import datetime, timezone
import re

from tasks_jira_changelog import changelog_events


def configured_origin(config):
    origin = config.get("origin") if isinstance(config, dict) else None
    if isinstance(origin, str) and config.keys() == {"origin"}:
        match = re.fullmatch(r"https://([a-zA-Z0-9.-]+)(?::([1-9][0-9]{0,4}))?/?", origin)
        if (match and int(match[2] or 443) <= 65535 and all(
                re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                for label in match[1].split("."))):
            return origin.rstrip("/").lower()
    raise ValueError("Configure one HTTPS origin without a path for this watcher.")


def _github(url, criteria, rule):
    from tasks_release_registration import release_source

    if not rule:
        raise ValueError("Enable GitHub events for this project.")
    kind, _, canonical = release_source(url, rule.repository)
    event = criteria["event"]
    result = {"provider": "github", "extension": "github-events", "url": canonical, "event": event}
    if event in ("eligible", "deployed") and criteria.keys() == {"event"}:
        return result
    if kind != "github":
        raise ValueError("Choose eligible or deployed for a commit.")
    if event == "merged" and rule.merge is not None and criteria.keys() == {"event"}:
        return result
    if event == "review" and criteria.keys() <= {"event", "state"}:
        if "state" in criteria:
            if criteria["state"] not in ("approved", "changes_requested"):
                raise ValueError("Choose approved or changes_requested for a review.")
            result["state"] = criteria["state"]
            kinds = ["review-" + criteria["state"].replace("_", "-")]
        else:
            kinds = ["review-approved", "review-changes-requested", "review-commented", "review-dismissed"]
        if any(kind in rule.activity for kind in kinds):
            return result
    if event == "ci-result" and criteria.keys() == {"event", "head_sha"}:
        head = criteria["head_sha"]
        if not isinstance(head, str) or not re.fullmatch("[a-f0-9]{40}", head) or not rule.tracked_checks:
            raise ValueError("Provide the full head SHA and configure tracked GitHub checks.")
        return {**result, "head_sha": head, "required_checks": [asdict(check) for check in rule.tracked_checks]}
    raise ValueError("Choose a configured GitHub event with its exact criteria.")


def normalize(url, criteria, rules):
    """Resolve one URL and its watcher-defined criteria against parsed project settings."""
    if not isinstance(url, str) or not isinstance(criteria, dict) or not isinstance(criteria.get("event"), str):
        raise ValueError("Provide a source URL and a JSON object with an event.")
    if url.lower().startswith("https://github.com/"):
        return _github(url, criteria, rules.get("github-events"))
    event = criteria["event"]
    if event == "status" and criteria.keys() == {"event", "status"}:
        status = criteria["status"]
        if not isinstance(status, str) or not status or status.strip() != status or not status.isprintable():
            raise ValueError("Name the exact Jira status.")
        provider, pattern = "jira", r"/browse/[A-Z][A-Z0-9_]*-[1-9][0-9]*"
    elif event in ("resolved", "acknowledged") and criteria.keys() == {"event"}:
        provider, pattern = "pagerduty", r"/incidents/[A-Z0-9]+"
    else:
        raise ValueError("Choose a Jira status or PagerDuty incident event with its exact criteria.")
    extension = provider + "-events"
    origin = rules.get(extension)
    if not origin or not re.fullmatch(re.escape(origin) + pattern, url):
        raise ValueError("Use a source URL on the configured watcher origin.")
    return {"provider": provider, "extension": extension, "url": url, **criteria}


def provider_event(provider, payload, rules):
    """Normalize one trusted Jira history or PagerDuty event, keeping only matching fields and identity."""
    if not isinstance(payload, dict):
        raise ValueError("Provide a provider event object.")
    try:
        if provider == "jira":
            issue = payload["issue"]
            history, = changelog_events(issue["id"], [payload["changelog"]], max_events=1)
            status, = [item for item in history.changes
                       if item["fieldtype"] == "jira" and item.get("fieldId") == "status"]
            if "self" in issue and not (isinstance(issue["self"], str)
                                        and issue["self"].startswith(rules["jira-events"] + "/")):
                raise ValueError("Wrong issue origin.")
            url = rules["jira-events"] + "/browse/" + issue["key"]
            condition = normalize(url, {"event": "status", "status": status["toString"]}, rules)
            event_id, at = history.event_id, history.created
        elif provider == "pagerduty":
            event = payload["event"]
            incident = event["data"]
            event_id, at = event["id"], event["occurred_at"]
            url = rules["pagerduty-events"] + "/incidents/" + incident["id"]
            if (incident["html_url"] != url or event["event_type"] != "incident." + incident["status"]
                    or not re.fullmatch(r"[A-Za-z0-9_-]+", event_id)):
                raise ValueError("Inconsistent PagerDuty incident event.")
            condition = normalize(url, {"event": incident["status"]}, rules)
        else:
            raise ValueError("Choose a Jira or PagerDuty watcher.")
        timestamp = datetime.fromisoformat(at)
        if timestamp.tzinfo is None:
            raise ValueError("Include the event time zone.")
        utc = timestamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        return {**condition, "event_id": event_id, "at": utc}
    except (KeyError, TypeError, OverflowError, ValueError):
        raise ValueError("Provide a valid event from a configured Jira or PagerDuty watcher.") from None
