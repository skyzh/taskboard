"""Validate source conditions and normalize observations from trusted project watchers."""

from dataclasses import asdict
from datetime import datetime, timezone
import re

ADAPTERS = {}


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
    matches = [name for name in ADAPTERS if (origin := rules.get(name + "-events"))
               and url.startswith(origin + "/")]
    if len(matches) != 1 or not criteria["event"].strip():
        raise ValueError("Choose an event and a source on one configured watcher origin.")
    provider = matches[0]
    validate, _ = ADAPTERS[provider]
    validate(url, criteria)
    return {"provider": provider, "extension": provider + "-events", "url": url,
            "event": criteria["event"], "criteria": criteria}


def provider_event(provider, payload, rules):
    """Revalidate a trusted reader's observation with the same criteria as registration."""
    if provider not in ADAPTERS or provider + "-events" not in rules:
        raise ValueError("Enable the registered source watcher for this project.")
    _, decode = ADAPTERS[provider]
    try:
        evidence = decode(payload)
        target = normalize(evidence["url"], evidence["criteria"], rules)
        event_id = evidence["event_id"]
        timestamp = datetime.fromisoformat(evidence["at"])
        if (target["provider"] != provider or timestamp.tzinfo is None
                or not isinstance(event_id, str) or not event_id.strip()):
            raise ValueError("Expected a matching provider, event identity and time zone.")
        utc = timestamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        return {**target, "event_id": event_id, "at": utc}
    except (KeyError, TypeError, OverflowError, ValueError):
        raise ValueError("Invalid event for this source watcher.") from None
