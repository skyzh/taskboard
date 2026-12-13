"""Validate GitHub references for the Taskboard service and its clients."""

import re


SOURCE = re.compile(r"https://github\.com/([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100})"
                    r"/(issues|pull)/([1-9][0-9]{0,18})/?")


def linked_source(target):
    """Return the stable owner/repo#number key and canonical GitHub URL."""
    match = SOURCE.fullmatch(target) if isinstance(target, str) else None
    if match is None or match[2] in (".", ".."):
        raise ValueError("Use a GitHub HTTPS issue or pull request URL.")
    owner, repo, kind, number = match.groups()
    repository = f"{owner}/{repo}".lower()
    return f"{repository}#{number}", f"https://github.com/{repository}/{kind}/{number}"
