"""Paired GitHub PR and timeline responses from the current REST contract."""


def merged_pull(number, at, **fields):
    return {"state": "closed", "merged": True, "merged_at": at, "number": number,
            "base": {"repo": {"full_name": "example/board"}}, **fields}


def merged_event(commit, at):
    return {"event": "merged", "id": 501, "created_at": at, "commit_id": commit,
            "commit_url": f"https://api.github.com/repos/example/board/commits/{commit}"}
