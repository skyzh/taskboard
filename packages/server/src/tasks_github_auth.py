"""Read the private token shared by the Taskboard GitHub REST readers."""

import os
from pathlib import Path
import re
import stat


def read_github_token(path):
    if path is None:
        return None
    private = Path(path).expanduser()
    if not private.is_absolute():
        raise ValueError("Use an absolute path to the private GitHub token file.")
    try:
        fd = os.open(private, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as token_file:
            info = os.fstat(token_file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise ValueError("Use an operator-owned GitHub token file with mode 0600 or 0400.")
            raw = token_file.read(513)
    except OSError:
        raise ValueError("The private GitHub token file is unavailable.") from None
    token = raw.rstrip(b"\r\n")
    if len(raw) > 512 or not re.fullmatch(rb"[A-Za-z0-9_]+", token):
        raise ValueError("The private GitHub token file must contain one token.")
    return token.decode("ascii")
