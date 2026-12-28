"""Assess one supplied experiment episode. Read JSON on stdin and print an owner report."""
import json
import math
import argparse
import sys
from collections import Counter
import re
from urllib.parse import unquote, urlsplit

DAY = 86400
REVIEWS = ("inception_code", "inception_cost", "stall")


def number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate JSON key: {key}")
        obj[key] = value
    return obj


def distinct(rows, field):
    seen = {}
    for row in rows:
        key = row[field]
        if not isinstance(key, str) or not key:
            raise ValueError(f"Missing or conflicting {field}")
        if key in seen:
            # Python equality treats true as 1 and false as 0, even in nested objects.
            if json.dumps(seen[key], sort_keys=True) != json.dumps(row, sort_keys=True):
                raise ValueError(f"Missing or conflicting {field}")
        else:
            seen[key] = row
    return list(seen.values())


def validate_recipe(record):
    recipe = record.get("recipe")
    if not isinstance(recipe, str) or not recipe.strip():
        raise ValueError("Expected a nonblank string recipe ID")


def comparable(spec, row):
    return (
        number(row.get("value"))
        and row.get("live") is True
        and row.get("matched") is True
        and row.get("recipe") == spec["recipe"]
        and all(number(row.get(k)) and row[k] >= limit
                for k, limit in spec["minimum"].items())
    )


def assess(spec, rows, start, now):
    best = spec.get("baseline")
    if best is not None and not number(best):
        raise ValueError("Invalid baseline")
    if not all(number(v) for v in spec["minimum"].values()):
        raise ValueError("Invalid comparison criteria")
    due = start + DAY
    unsuccessful = 0
    trigger = None
    attempts = []
    # Receipt identity and arrival order do not define an intervention.
    finals = []
    sources = {}
    for row in rows:
        if row["kind"] == "final":
            sources.setdefault(row["round"], []).append(row["id"])
            finals.append({k: v for k, v in row.items() if k not in ("id", "received")})
    ordered = sorted(distinct(finals, "round"), key=lambda r: r["at"])
    if len({r["at"] for r in ordered}) != len(ordered):
        raise ValueError("Ambiguous round order")
    for row in ordered:
        at = row["at"]
        if trigger or at >= due:
            result = "after cutoff"
        elif best is None or not comparable(spec, row):
            result = "inconclusive"
        elif row["value"] < best:
            best, due, unsuccessful = row["value"], at + DAY, 0
            result = "improved"
        else:
            result = "flat" if row["value"] == best else "worse"
            unsuccessful += 1
            if unsuccessful == 2:
                trigger = {"reason": "two unsuccessful rounds", "at": at}
        attempts.append({"round": row["round"], "at": at, "value": row.get("value"),
                         "result": result,
                         "evidence": sorted(sources[row["round"]])})
    if not trigger and now >= due:
        trigger = {"reason": "24 hours", "at": due}
    return {"unit": spec["unit"], "baseline": spec.get("baseline"), "best": best,
            "deadline": due, "attempts": attempts, "trigger": trigger}


def snapshot(data, rows, now):
    known = [row for row in rows if row["received"] <= now]
    metrics = {name: assess(spec, [r for r in known if r.get("metric") == name],
                            data["start"], now)
               for name, spec in data["metrics"].items()}
    first = min((m["trigger"]["at"] for m in metrics.values() if m["trigger"]),
                default=None)
    return {"as_of": now, "first_trigger_at": first, "metrics": metrics}


def board_key(url):
    """Supported board origins use plain ASCII DNS names and simple mounts."""
    host = url.hostname
    if (url.scheme != "https" or not host or url.username is not None
            or "[" in url.netloc or not url.netloc.isascii() or len(host) > 253
            or url.netloc.endswith(":") or url.port == 0):
        return None
    labels = host.split(".")
    if len(labels) < 2 or not re.fullmatch(r"[a-z]+", labels[-1]):
        return None
    if any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s) for s in labels):
        return None
    if "//" in url.path or not re.fullmatch(r"[A-Za-z0-9._~/-]*", url.path):
        return None
    mount = []
    for part in url.path.split("/"):
        if part == "..":
            if mount:
                mount.pop()
        elif part not in ("", "."):
            mount.append(part)
    return (host, url.port or 443, tuple(mount))


def reference_key(value, boards, *, declaration=False):
    """Preserve opaque documentation references separately from Activity."""
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 for c in value):
        return None
    try:
        url = urlsplit(value)
        if url.scheme != "https" or not url.hostname or url.username is not None:
            return None
        board = board_key(url)
        if declaration:
            return board if "?" not in value and "#" not in value else None
        anchor = url.fragment.partition("?")[0]
        match = re.fullmatch(r"event-([1-9][0-9]{0,15})-log", anchor)
        if match and board in boards and int(match[1]) <= 2**53 - 1:
            return ("activity", board, int(match[1]))
        if re.match(r"event-[0-9]", unquote(anchor), re.I) or not (url.path or url.fragment):
            return None
        return ("document", url.hostname, url.port, url.path, url.query, url.fragment)
    except ValueError:
        return None


def activity_key(value, boards):
    key = reference_key(value, boards)
    return key if key and key[0] == "activity" else None


def review_phases(data, known, mounts):
    """Check supplied documentation, without attesting to the linked records."""
    boards = {reference_key(v, (), declaration=True) for v in mounts} if isinstance(mounts, (list, tuple)) else set()
    boards.discard(None)
    owner = data["owner"]
    pilot = data.get("pilot_at")
    pilot_ref = data.get("pilot_ref")
    phases = {scope: [] for scope in REVIEWS}
    visible = [r for r in known if r["kind"] == "review"]
    fields = ("request", "pickup", "outcome")
    counts = Counter(activity_key(r.get(k), boards) for r in visible for k in fields)
    for row in visible:
        scope = row.get("scope")
        if scope not in REVIEWS:
            raise ValueError("Unknown review scope")
        reviewer = row.get("reviewer")
        refs = [row.get(k) for k in fields]
        times = [row.get("request_at"), row.get("pickup_at"), row["at"]]
        boundary, source = ((row.get("stall_at"), row.get("stall_ref"))
                            if scope == "stall" else (pilot, pilot_ref))
        issues = []
        keys = [activity_key(v, boards) for v in refs]
        if None in keys:
            issues.append("missing or invalid reference")
        if any(key is not None and counts[key] > 1 for key in keys):
            issues.append("repeated review reference")
        if not all(number(t) for t in times) or times != sorted(times):
            issues.append("missing or unordered times")
        names = [v.strip().lstrip("@").casefold() if isinstance(v, str) else "" for v in (owner, reviewer)]
        if row.get("independent") is not True or not all(names) or names[0] == names[1]:
            issues.append("independence unsupported")
        finding = row.get("finding")
        if row.get("outcome_scope") != scope or not isinstance(finding, str) or not finding.strip():
            issues.append("scope or finding unsupported")
        if activity_key(source, boards) is None or not number(boundary) or not data["start"] <= boundary <= data["as_of"]:
            issues.append("phase timing unknown")
        elif scope != "stall" and row["at"] > boundary:
            issues.append("late")
        elif scope == "stall" and number(times[0]) and times[0] < boundary:
            issues.append("request before stall")
        phases[scope].append({
            "reviewer": reviewer, "request": refs[0], "request_at": times[0],
            "pickup": refs[1], "pickup_at": times[1], "outcome": refs[2], "outcome_at": times[2],
            "received": row["received"], "finding": finding, "boundary_at": boundary,
            "boundary_ref": source, "issues": issues,
        })
    return [{"scope": scope, "owner": owner, "records": rows,
             "status": "missing" if not rows else "documented" if any(not r["issues"] for r in rows) else "gap"}
            for scope, rows in phases.items()]


def report(data, *, trusted_mounts=()):
    start, now = data["start"], data["as_of"]
    if not number(start) or not number(now) or now < start or not data["metrics"]:
        raise ValueError("Invalid episode")
    options = distinct(data["alternatives"], "action")
    if len(options) not in (2, 3) or not any(o["action"] == "remove" for o in options):
        raise ValueError("Supply two or three alternatives including removal")
    for spec in data["metrics"].values():
        validate_recipe(spec)
    rows = distinct(data["evidence"], "id")
    for row in rows:
        if (not number(row["at"]) or not number(row["received"])
                or not start <= row["at"] <= row["received"]):
            raise ValueError("Invalid evidence time")
        if row["kind"] not in ("review", "sample", "final", "decision"):
            raise ValueError("Unknown evidence kind")
        if row["kind"] == "final":
            validate_recipe(row)
        if row["kind"] != "review" and row["metric"] not in data["metrics"]:
            raise ValueError("Unknown metric")
    known = sorted((r for r in rows if r["received"] <= now),
                   key=lambda r: (r["received"], r["id"]))
    phases = review_phases(data, known, trusted_mounts)
    decisions = [r for r in known if r["kind"] == "decision"]
    prior = data.get("previous_as_of")
    if prior is not None and (not number(prior) or not start <= prior <= now):
        raise ValueError("Invalid comparison time")
    cost = data.get("cost") or {}
    total, sender = cost.get("total_cpu_pct"), cost.get("sender_cpu_pct")
    if any(v is not None and not number(v) for v in (total, sender, cost.get("labor_hours"))):
        raise ValueError("Invalid cost")
    money = cost.get("money")
    if money is not None and (not number(money.get("amount")) or not money.get("currency")):
        raise ValueError("Supply amount and currency together")
    residual = round(total - sender, 6) if number(total) and number(sender) and sender <= total else None
    return {
        "episode": [data["project"], data["ticket"], data["episode"]],
        "owner": data["owner"],
        "current": snapshot(data, rows, now),
        "previous": snapshot(data, rows, prior) if prior is not None else None,
        "decisions": decisions,
        "review_evidence": [r for r in known if r["kind"] == "review"],
        "sample_ids": [r["id"] for r in known if r["kind"] == "sample"],
        "review_phases": phases,
        "review_basis": "Supplied records only. Verify identity, scope, independence and linked contents separately.",
        "review_gaps": [p["scope"] for p in phases if p["status"] != "documented"],
        "cost": {"total_cpu_pct": total, "sender_cpu_pct": sender,
                 "other_cpu_points": residual, "labor_hours": cost.get("labor_hours"),
                 "money": money},
        "alternatives": options,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--trusted-mount", action="append", default=[])
    args = parser.parse_args()
    data = json.load(sys.stdin, object_pairs_hook=unique_keys)
    print(json.dumps(report(data, trusted_mounts=args.trusted_mount), indent=2, allow_nan=False))
