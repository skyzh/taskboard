"""Read only the named agent header in Raft CLI user info."""

import re


def named_status(info, handle):
    header = re.split(r"\n(?:Description |### )", info, maxsplit=1)[0].splitlines()
    users = [line.casefold() for line in header if line.startswith("User: ")]
    kinds = [line for line in header if line.startswith("Kind: ")]
    statuses = [line for line in header if line.startswith("Status: ")]
    if users != [f"user: @{handle}".casefold()] or kinds != ["Kind: agent"] or len(statuses) != 1:
        return None
    status = statuses[0]
    # Newer carriers put the detail on a quoted line immediately below the status.
    if status.startswith("Status: active; online:") and "Activity detail:" in header:
        return None
    if status == "Status: active; online" and "Activity detail:" in header:
        start = header.index(status) + 1
        if header.count("Activity detail:") != 1 or header[start:start + 2] != ["Activity detail:", "  │ Idle"]:
            return None
        if len(header) > start + 2 and header[start + 2].lstrip().startswith("│"):
            return None
        return "Status: active; online: Idle"
    return status
