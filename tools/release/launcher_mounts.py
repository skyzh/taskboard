"""Dynamic [Service] entries shared by both SQLite slots and disposable CI."""

from pathlib import Path
import re


def launcher_mounts(operator, plan, status):
    """Overlay the runtime with writable status, then restore its two pinned inputs.

    The caller prepares matching empty directory/file targets under status and
    retains the unit's fixed mounts. Paths are host paths, not resolved aliases.
    """
    operator, plan, status = map(Path, (operator, plan, status))
    runtime = plan.parent
    for path in (operator, plan, status):
        if not path.is_absolute() or ".." in path.parts or not re.fullmatch(r"/[A-Za-z0-9_./@+-]+", str(path)):
            raise ValueError("Use plain absolute systemd mount paths.")
    if runtime == Path("/") or operator.parent != runtime / "continuous" or plan.suffix != ".json":
        raise ValueError("Expected the operator and job plan under one runtime.")
    return (f"BindPaths={status}:{runtime}", f"BindReadOnlyPaths={operator}", f"BindReadOnlyPaths={plan}")
