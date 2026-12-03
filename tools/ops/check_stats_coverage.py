#!/usr/bin/env python3
"""Check two settled UTC minutes of signed Taskboard Stats for the Project T pilot."""

from argparse import ArgumentParser
from datetime import datetime, timedelta, timezone
import json
import subprocess


REPORTERS = ("Beacon", "Caliper", "Gauge", "Herald", "Lens", "Loom", "Meter", "Prism")
MINUTE = timedelta(minutes=1)
SCOPES = ("Project T", "All projects")
STATES = ("working", "idle", "unavailable", "unknown")


def timestamp(value):
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def utc(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != timedelta(0) or timestamp(parsed) != value:
        raise ValueError("Invalid UTC timestamp.")
    return parsed


def read_projection(start, end):
    command = [
        "raft", "integration", "invoke", "--service", "tasks-board", "--action", "stats-runtime-coverage",
        "--param", "project=T", "--param", f"from={timestamp(start)}", "--param", f"to={timestamp(end)}", "--json",
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise ValueError("Signed read failed.")
    reply = json.loads(result.stdout)
    if reply["ok"] is not True:
        raise ValueError("Signed read failed.")
    return reply["data"]["result"]


def readings(intervals, start, end):
    if not isinstance(intervals, list):
        raise ValueError("Invalid intervals.")
    slots = {}
    cursor = start
    for interval in intervals:
        left, right = utc(interval["start_at"]), utc(interval["end_at"])
        state, accepted = interval["state"], interval["readings"]
        activity, status = interval.get("raft_activity"), interval.get("raft_status")
        if (left != cursor or not left < right <= end or right.second or
                state not in STATES or not isinstance(accepted, list) or
                any(value is not None and not (isinstance(value, str) and value)
                    for value in (activity, status))):
            raise ValueError("Invalid runtime interval.")
        if accepted:
            minutes = (right - left) // MINUTE
            if len(accepted) != minutes:
                raise ValueError("Invalid reading count.")
            for offset, observed_at in enumerate(accepted):
                minute = left + offset * MINUTE
                if not minute <= utc(observed_at) < minute + MINUTE:
                    raise ValueError("Reading did not fall in its reported minute.")
                slots[minute] = (observed_at, state, activity, status)
        elif state != "unknown" or activity is not None or status is not None:
            raise ValueError("An unobserved minute carried a runtime state.")
        cursor = right
    if cursor != end:
        raise ValueError("Runtime intervals did not cover the requested range.")
    return slots


def index_reporters(projection, start, end):
    agents = projection["agents"]
    if (projection["from"] != timestamp(start) or projection["to"] != timestamp(end) or
            not isinstance(agents, list)):
        raise ValueError("Wrong Stats range.")
    indexed = {name.casefold(): [] for name in REPORTERS}
    stable_ids = set()
    for agent in agents:
        name, stable_id = agent["name"].casefold(), agent["id"]
        if not isinstance(stable_id, str) or not stable_id or stable_id in stable_ids:
            raise ValueError("Invalid stable reporter ID.")
        stable_ids.add(stable_id)
        if name in indexed:
            indexed[name].append((stable_id, readings(agent["intervals"], start, end)))
    return indexed


def coverage(result, start, end):
    project, all_projects = result["project"], result["all"]
    if project["project"] != "T" or all_projects["scope"] != "all" or not isinstance(all_projects["projects"], list):
        raise ValueError("Wrong Stats scope.")
    scopes = (index_reporters(project, start, end), index_reporters(all_projects, start, end))
    problems = []
    if not any(samples for agents in scopes for entries in agents.values() for _, samples in entries):
        affected = ", ".join(REPORTERS)
        return [f"The signed result contains no accepted readings for {affected}. Check the enrolled reporters."]
    if not any(entry["project"] == "T" for entry in all_projects["projects"]):
        problems.append("The All projects projection omits Project T.")
    for name in REPORTERS:
        matches = [agents[name.casefold()] for agents in scopes]
        for scope, entries in zip(SCOPES, matches, strict=True):
            if len(entries) != 1:
                issue = "missing" if not entries else "ambiguous"
                problems.append(f"{name} is {issue} in {scope}. Check the enrolled reporter.")
                continue
            _, samples = entries[0]
            for minute in (start, start + MINUTE):
                sample = samples.get(minute)
                if sample is None:
                    last = max((row[0] for slot, row in samples.items() if slot < minute), default=None)
                    context = f" Reporter is stale. Last accepted reading was {last}." if last else ""
                    problems.append(f"{name} has a gap in {scope} at {timestamp(minute)}.{context}")
                elif sample[1] == "unknown" and (sample[2] is None or sample[3] is None):
                    problems.append(
                        f"{name} has an accepted Unknown reading in {scope} for {timestamp(minute)} "
                        f"(observed at {sample[0]}). Check the enrolled reporter."
                    )
        if any(len(entries) != 1 for entries in matches):
            continue
        (project_id, project_samples), (all_id, all_samples) = (entries[0] for entries in matches)
        if project_id != all_id:
            problems.append(f"{name} has a stable ID mismatch between Project T and All projects.")
            continue
        for minute in sorted(project_samples.keys() & all_samples.keys()):
            if project_samples[minute] != all_samples[minute]:
                problems.append(f"{name} has a reading mismatch at {timestamp(minute)} between the two scopes.")
    return problems


def main(argv=None, *, now=None):
    ArgumentParser(description=__doc__, allow_abbrev=False).parse_args(argv)
    clock = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    end = clock.replace(second=0, microsecond=0) - MINUTE
    start = end - 2 * MINUTE
    try:
        result = read_projection(start, end)
        problems = coverage(result, start, end)
    except (OSError, subprocess.TimeoutExpired, KeyError, TypeError, ValueError, AttributeError):
        print("Signed Stats coverage unavailable. Check Raft authentication, Project T access, and the read action.")
        return 1
    print(f"Signed Stats coverage for {timestamp(start)} through {timestamp(end)} (end exclusive).")
    print("Outside expected coverage: Archivist (stopped in the configured roster).")
    for message in problems:
        print(message)
    if problems:
        return 1
    print(f"All {len(REPORTERS)} reporters have matching accepted readings in both settled minutes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
