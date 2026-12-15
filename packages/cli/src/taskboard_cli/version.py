"""Report the running CLI checkout revision on the ordinary context request."""

from pathlib import Path
import re
from subprocess import DEVNULL, PIPE, SubprocessError, run
import sys


def checkout_revision():
    source = Path(__file__).resolve()
    if len(source.parents) < 5 or source.parents[3].name != "packages":
        return None
    root = source.parents[4]
    if (root / ".git").exists():
        try:
            result = run(["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
                         stdout=PIPE, stderr=DEVNULL, timeout=2, text=True, check=True)
        except (OSError, SubprocessError):
            return None
        revision = result.stdout.strip()
        if re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", revision):
            return revision
    return None


def cli_context(board):
    revision = checkout_revision()
    context = board.invoke("context", {"cli_version": revision}) if revision else board.invoke("context")
    if warning := context.get("version_warning"):
        print(warning, file=sys.stderr)
    return context
