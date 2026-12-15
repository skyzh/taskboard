"""Update selected installed user units under the queue and release locks."""

from pathlib import Path
import json
import os
import re
import stat
from tempfile import NamedTemporaryFile

from release_plan import ReleaseRejected, verify_manifest, write_json


PACKAGED = {
    "taskboard-deploy.service", "taskboard-deploy.timer", "taskboard-notifications.service",
    "taskboard-deferral-tick.service", "taskboard-deferral-tick.timer",
    "taskboard-recurring-tick.service", "taskboard-recurring-tick.timer", "taskboard-slot-restore.service",
}
JOURNAL = ".taskboard-units.json"


def _journal(directory):
    info = directory.lstat()
    if (not stat.S_ISDIR(info.st_mode) or directory.resolve() != directory or info.st_uid != os.getuid()
            or info.st_mode & 0o022):
        raise ReleaseRejected("Use an operator-owned systemd user directory without writable group or public access.")
    path = directory / JOURNAL
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o7077:
            raise ReleaseRejected("The unit recovery journal must be a private operator file.")
    return path


def _saved(journal):
    saved = json.loads(journal.read_text(encoding="utf-8"))
    if (not re.fullmatch("[0-9a-f]{64}", saved["digest"])
            or not set(saved["prior"]) <= set(saved["units"]) <= PACKAGED):
        raise ReleaseRejected("Invalid Taskboard unit in the recovery journal.")
    for record in saved["prior"].values():
        if (not isinstance(record["text"], str) or type(record["mode"]) is not int
                or record["mode"] & ~0o755):
            raise ReleaseRejected("Invalid unit permissions or content in the recovery journal.")
    return saved


def pending(directory: Path):
    journal = _journal(directory)
    return _saved(journal)["digest"] if journal.exists() else None


def _installed(path):
    if path.name not in PACKAGED or path.is_symlink() or not path.is_file():
        raise ReleaseRejected("Select installed regular Taskboard units only.")
    info = path.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o7022:
        raise ReleaseRejected("Check the installed Taskboard unit ownership and permissions.")
    return {"text": path.read_bytes().decode("utf-8"), "mode": stat.S_IMODE(info.st_mode)}


def _replace(path, text, mode):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stage:
        temporary = Path(stage.name)
        stage.write(text.encode("utf-8"))
        os.fchmod(stage.fileno(), mode)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    if _installed(path) != {"text": text, "mode": mode}:
        raise ReleaseRejected("The installed Taskboard unit does not match the staged bytes.")


def _timer_settings(text):
    # Preserve repeated directives and their order, including empty reset lines.
    return [line for line in map(str.strip, text.splitlines())
            if line and not line.startswith(("#", ";", "Description="))]


def _deadlines(directory, run):
    # Observe external timers (including hourly CI) as well as the bundled ones.
    names = sorted(path.name for path in directory.glob("*.timer") if not path.name.startswith("-"))
    if not names:
        return {}
    result = run(["systemctl", "--user", "show", *names, "--all",
                  "--property=Id,NextElapseUSecRealtime,NextElapseUSecMonotonic,LastTriggerUSec"],
                 capture_output=True, text=True, check=True, timeout=10)
    observed = {}
    for section in result.stdout.strip().split("\n\n"):
        values = dict(line.split("=", 1) for line in section.splitlines() if "=" in line)
        if not {"Id", "NextElapseUSecRealtime", "NextElapseUSecMonotonic", "LastTriggerUSec"} <= values.keys():
            raise ReleaseRejected("Cannot verify user timer deadlines.")
        observed[values["Id"]] = values
    return observed


def _reload(directory, before, changed, run):
    run(["systemctl", "--user", "daemon-reload"], check=True, timeout=30)
    for name in changed:
        response = run(["systemctl", "--user", "show", name, "--property=LoadState,NeedDaemonReload,FragmentPath"],
                       capture_output=True, text=True, check=True, timeout=5)
        props = dict(line.split("=", 1) for line in response.stdout.splitlines() if "=" in line)
        if (props.get("LoadState") != "loaded" or props.get("NeedDaemonReload") != "no"
                or props.get("FragmentPath") != str(directory / name)):
            raise ReleaseRejected("The user manager did not load the expected installed unit.")
    after = _deadlines(directory, run)
    # A timer firing normally during the reload advances its next deadline.
    for name, old in before.items():
        new = after.get(name)
        if new is None or (old["LastTriggerUSec"] == new["LastTriggerUSec"] and old != new):
            raise ReleaseRejected("User timer deadline changed during unit reload.")


def install(release: Path, digest: str, directory: Path, units: list[str], *, run) -> bool:
    """Keep prior bytes until the caller confirms application and sender health."""
    if (not isinstance(units, list) or not all(isinstance(name, str) and name in PACKAGED for name in units)
            or len(set(units)) != len(units)):
        raise ReleaseRejected("Choose distinct packaged Taskboard user units.")
    journal = _journal(directory)
    files = set(verify_manifest(release, digest))
    changes = {}
    installed = {}
    for name in units:
        source = Path("tools/release/systemd") / name
        if source not in files:
            raise ReleaseRejected("The checked release omits a managed user unit.")
        current = _installed(directory / name)
        text = (release / source).read_bytes().decode("utf-8")
        if current["text"] == text:
            continue
        if name.endswith(".timer") and _timer_settings(current["text"]) != _timer_settings(text):
            raise ReleaseRejected("Review timer schedule changes separately before upgrading the unit.")
        installed[name] = current
        changes[name] = text

    if journal.exists():
        saved = _saved(journal)
        if saved["digest"] != digest or saved["units"] != units:
            raise ReleaseRejected("Recover the previous Taskboard unit update first.")
        if any(saved["prior"].get(name) != installed[name] for name in changes):
            raise ReleaseRejected("An installed unit changed outside the pending update.")
        before = saved["deadlines"]
    elif changes:
        before = _deadlines(directory, run)
        write_json(journal, {"digest": digest, "units": units, "prior": installed, "deadlines": before})
    else:
        return False

    for name, text in changes.items():
        _replace(directory / name, text, installed[name]["mode"])
    # On interrupted replay all bytes may already be installed but not loaded.
    _reload(directory, before, _saved(journal)["prior"], run)
    return True


def restore(directory: Path, *, run):
    """Recover a failed or interrupted switch, retaining evidence on reload failure."""
    journal = _journal(directory)
    if not journal.exists():
        return
    saved = _saved(journal)
    for name, prior in saved["prior"].items():
        path = directory / name
        if _installed(path) != prior:
            _replace(path, prior["text"], prior["mode"])
    _reload(directory, saved["deadlines"], saved["prior"], run)
    finish(directory)


def finish(directory: Path):
    _journal(directory).unlink(missing_ok=True)
