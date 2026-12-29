"""Disposable generation builder. No installer, management commands or live defaults."""
from pathlib import Path
from uuid import uuid4
import json

import managed_start
from release_plan import committed_schema, file_hash, staged_schema, verify_manifest
from writer_fence import Admission, digest, publish

UNITS = ("deploy", "notifications", "slot-restore")


def render(directory, generation, settings, *, single_owner=False):
    directory.mkdir(mode=0o700)
    config = dict(settings, writer_generation=generation)
    managed_start.require_generation(config, generation)
    publish(directory / "slots.json", config)
    for key in UNITS:
        if single_owner and key == "notifications":
            continue
        name = f"taskboard-{key}.service"
        template = Path(__file__).with_name("systemd") / name
        text = template.read_text()
        if (text.count("@WRITER_GENERATION@") != 1 or "--writer-generation @WRITER_GENERATION@" not in text
                or "Environment=TASKS_REQUIRE_CURRENT_SCHEMA=1" not in text.splitlines()):
            raise ValueError("Invalid managed template.")
        (directory / name).write_text(text.replace("@WRITER_GENERATION@", generation))
    return config


def stage(layout, slots, scope, roles, settings):
    """Under a single test controller, stage new files without opening admission."""
    db = layout.database
    gate = Admission(layout)
    if set(roles) != {"sender", *map(str, slots.units)} or settings["units"] != {
            str(port): unit for port, unit in slots.units.items()}:
        raise ValueError("Require both slots and the sender.")
    if Path(json.loads(scope.read_bytes())["ledger"]).resolve(strict=True) != db:
        raise ValueError("Wrong fixture ledger.")
    if not gate.lock.exists():
        if gate.state.exists():
            raise ValueError("Missing provisioned lease.")
        gate.lock.touch(mode=0o600, exist_ok=False)
    if gate.state.exists() and set(gate.read()) != {"closed"}:
        raise ValueError("Close admission first.")
    gate.drained()
    heads = set()
    for release in set(roles.values()):
        if release.parent != layout.releases or release.resolve() != release:
            raise ValueError("Use the isolated release directory.")
        files = verify_manifest(release, release.name)
        if not all(Path(p) in files for p in ("tasks", "tasks_managed_ready.py", "tools/migrate_database.py")):
            raise ValueError("Missing managed entry.")
        heads.add(staged_schema(slots, release, "head")["head"])
    if len(heads) != 1:
        raise ValueError("Mixed schema targets.")
    binding = dict(epoch=uuid4().hex, database=str(db), ledger=managed_start.identity(db.stat()),
                   lease=managed_start.identity(gate.lock.stat()), scope=file_hash(scope),
                   launcher=file_hash(Path(managed_start.__file__)), schema=heads.pop(),
                   roles={k: str(v) for k, v in roles.items()})
    key = digest(binding)
    directory = db.parent / key
    render(directory, key, settings)
    publish(directory / "binding.json", binding)
    return directory


def open_fixture(layout, directory):
    """Only synthetic host evidence in the fixture suite can pass preflight."""
    gate = Admission(layout)
    binding = json.loads((directory / "binding.json").read_bytes())
    key = digest(binding)
    settings = json.loads((directory / "slots.json").read_bytes())
    managed_start.require_generation(settings, key)
    managed_start.preflight(layout.database, key)
    if (directory != layout.database.parent / key or gate.hold.exists()
            or (gate.state.exists() and set(gate.read()) != {"closed"})
            or binding["lease"] != managed_start.identity(gate.lock.stat())
            or binding["database"] != str(layout.database)
            or committed_schema(layout.database) != (binding["ledger"], binding["schema"])):
        raise ValueError("Generation is not ready.")
    for name in UNITS:
        unit = f"taskboard-{name}.service"
        expected = (Path(__file__).with_name("systemd") / unit).read_text().replace("@WRITER_GENERATION@", key)
        if (directory / unit).read_text() != expected:
            raise ValueError("Rendered unit changed.")
    gate.drained()
    (directory / "spent").touch(exist_ok=False)
    publish(gate.state, {"open": binding})
    return settings
