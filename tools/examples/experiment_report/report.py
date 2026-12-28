"""Assess one supplied experiment episode. Read JSON on stdin and print an owner report."""
import json
import math
import sys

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


def report(data):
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
    reviewed = {r["scope"] for r in known if r["kind"] == "review"
                and r.get("independent") is True and r.get("reviewer")
                and r["reviewer"] != data["owner"]}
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
        "review_gaps": [scope for scope in REVIEWS if scope not in reviewed],
        "cost": {"total_cpu_pct": total, "sender_cpu_pct": sender,
                 "other_cpu_points": residual, "labor_hours": cost.get("labor_hours"),
                 "money": money},
        "alternatives": options,
    }


if __name__ == "__main__":
    print(json.dumps(report(json.load(sys.stdin, object_pairs_hook=unique_keys)), indent=2, allow_nan=False))
