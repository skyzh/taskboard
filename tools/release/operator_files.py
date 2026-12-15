"""Switch a real, code-only operator directory under the queue and release locks."""

import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
from tempfile import TemporaryDirectory

from release_plan import ReleaseRejected, file_hash, verify_manifest


_TOOLS = Path("tools/release")
_CHECKS = _TOOLS / "checks"
_ENTRYPOINTS = {_TOOLS / "deploy_hosted.py", _TOOLS / "operator_deploy.py"}


def _managed(path):
    if path.parent == _TOOLS:
        return path.suffix in {".py", ".mjs", ".sh"} or path.name in {"README.md", "supported-runner.txt"}
    if path.parent == _TOOLS / "systemd":
        return path.suffix in {".service", ".timer"}
    if path.parts[:1] == ("packages",):
        return path.parts[1:3] in (("client", "src"), ("server", "src"), ("cli", "src")) and path.suffix == ".py"
    return path == Path("tools/checkout.py")


def _directory(path):
    if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_dir():
        raise ReleaseRejected("Use a real, absolute operator or release directory.")


def _inventory(root):
    _directory(root)
    files = {}
    directories = [root]
    while directories:
        for path in directories.pop().iterdir():
            relative = path.relative_to(root)
            if path.is_symlink():
                raise ReleaseRejected("Operator packages cannot contain links.")
            if path.is_dir():
                directories.append(path)
                continue
            if not path.is_file() or not (_managed(relative) or relative.parent == _CHECKS):
                raise ReleaseRejected("Keep local settings and unrelated files outside the managed operator directory.")
            files[relative] = file_hash(path)
    if not _ENTRYPOINTS.issubset(files):
        raise ReleaseRejected("The installed operator package is missing its launchers.")
    return files


def _pin(files):
    return sha256(json.dumps(sorted((str(path), digest) for path, digest in files.items())).encode()).hexdigest()


def _exchange(first, second):
    """Keep the installed entry points reachable across the whole switch."""
    libc = ctypes.CDLL(None, use_errno=True)
    left, right = os.fsencode(first), os.fsencode(second)
    if sys.platform == "linux":
        # AT_FDCWD, RENAME_EXCHANGE
        result = libc.renameat2(-100, left, -100, right, 2)
    elif sys.platform == "darwin":
        result = libc.renamex_np(left, right, 2)  # RENAME_SWAP
    else:
        raise ReleaseRejected("The operator filesystem must support atomic directory exchange.")
    if result:
        raise OSError(ctypes.get_errno(), "Cannot exchange the operator directories.")


def _pending(operator):
    return operator.with_name(f".{operator.name}.update")


def _state(operator):
    pending = _pending(operator)
    _directory(pending)
    record = pending / "pins.json"
    if record.is_symlink() or not record.is_file() or {p.name for p in pending.iterdir()} != {"pins.json", "other"}:
        raise ReleaseRejected("Reconcile the pending operator exchange before continuing.")
    pins = json.loads(record.read_text(encoding="utf-8"))
    if not isinstance(pins, dict) or set(pins) != {"release", "previous", "candidate"} or not all(
        isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) for value in pins.values()
    ):
        raise ReleaseRejected("Check the saved operator package pins.")
    active = _pin(_inventory(operator))
    other = _pin(_inventory(pending / "other"))
    if {active, other} != {pins["previous"], pins["candidate"]} or active == other:
        raise ReleaseRejected("Operator package readback differs from the saved exchange pins.")
    return pins, active == pins["candidate"]


def pending(operator):
    """Return the checked release tied to an unfinished exchange, if any."""
    path = _pending(operator)
    if not path.exists() and not path.is_symlink():
        return None
    return _state(operator)[0]["release"]


def install(release, digest, operator):
    """Stage a verified code package. Keep the old tree through worker health checks."""
    _directory(release)
    _directory(operator)
    if release.is_relative_to(operator) or operator.is_relative_to(release):
        raise ReleaseRejected("Keep the installed operator separate from the application.")
    source = {p: file_hash(release / p) for p in verify_manifest(release, digest) if _managed(p)}
    if not _ENTRYPOINTS.issubset(source):
        raise ReleaseRejected("The checked release is missing operator entry points.")
    installed = _inventory(operator)
    # The check package has its own approved digest in operator settings.
    checks = {p: value for p, value in installed.items() if p.parent == _CHECKS}
    target = {**source, **checks}
    pending = _pending(operator)
    if pending.exists() or pending.is_symlink():
        pins, switched = _state(operator)
        if pins["release"] != digest or pins["candidate"] != _pin(target):
            raise ReleaseRejected("Finish the previous operator exchange before installing another release.")
        if switched:
            return True
    else:
        if installed == target:
            return False
        with TemporaryDirectory(dir=operator.parent) as temporary:
            stage = Path(temporary) / "update"
            other = stage / "other"
            for path in target:
                destination = other / path
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2((operator if path in checks else release) / path, destination)
            other.chmod(stat.S_IMODE(operator.stat().st_mode))
            if _inventory(other) != target:
                raise ReleaseRejected("The staged operator package failed verification.")
            pins = {"release": digest, "previous": _pin(installed), "candidate": _pin(target)}
            (stage / "pins.json").write_text(json.dumps(pins), encoding="utf-8")
            stage.rename(pending)
    _exchange(operator, pending / "other")
    if not _state(operator)[1]:
        raise ReleaseRejected("The operator package did not switch.")
    return True


def _resolve(operator, rollback):
    pending = _pending(operator)
    if not pending.exists() and not pending.is_symlink():
        return False
    _, switched = _state(operator)
    if rollback and switched:
        _exchange(operator, pending / "other")
        if _state(operator)[1]:
            raise ReleaseRejected("The original operator package was not restored.")
    elif not rollback and not switched:
        raise ReleaseRejected("The operator package did not switch.")
    # Retire only the verified exchange. A retry never sees a partially removed tree.
    with TemporaryDirectory(dir=operator.parent) as temporary:
        pending.rename(Path(temporary) / "retired")
    return switched


def restore(operator):
    return _resolve(operator, rollback=True)


def finish(operator):
    return _resolve(operator, rollback=False)
