"""Offline, retained WAL 0024 only. No history repair."""
from contextlib import closing
from pathlib import Path
from hashlib import sha256
import json
from uuid import NAMESPACE_URL, uuid5
import sqlite3

from taskboard_server.storage_schema import retained_sqlite_layout as layout
from taskboard_server import watcher_identity

LAYOUTS = {
    "13799ae21241c3ead96b22190a534caf493c1210c4dcb59b4af80a7e128f822d",
    "89f5c0c78510e77ac0173aa38809de25107de9b30737c0254a39761465541c67",
}
SESSION = "4106e7e3c1f6300b52af6c396f613218d44e187b50eb55ebbe831cf585305418"


# This reconstructed catalog pairs only with the original Raft session DDL.
# The human-day store retains the standard layout for every ledger.
WATCH_PROOF_LEDGER = "131928ccf4ed3ad6086128e5c781c19f3471cca353f92d10322189ee84d907d4"
WATCH_PROOF_RAFT = "693d96ad3b0a26e28f171df4ccfba6d8e37a84c4638da2757afe5b408b8a370a"


def identity(path, expected):
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), "missing store")
    info = path.stat()
    require(f"{info.st_dev}:{info.st_ino}" == expected, "file identity")


def pins(arg, board, config):
    pieces = arg.split(",")
    require(len(pieces) == 5 and len(set(pieces[:3])) == 3 and (pieces[3] in LAYOUTS or pieces[3] == WATCH_PROOF_LEDGER),
            "invalid binding")
    require(config.get("session_dir") and config.get("human_session_installation_id"), "session profile")
    identity(board, pieces[0])
    raft_layout = WATCH_PROOF_RAFT if pieces[3] == WATCH_PROOF_LEDGER else SESSION
    return [(pieces[1], raft_layout), (pieces[2], SESSION)]


def check_session(path, expected, expected_layout):
    identity(path, expected)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        require(layout(db) == expected_layout, "session layout")


def require(ok, reason):
    if not ok:
        raise ValueError(f"Retained startup refused: {reason}.")


def check_watch_proof(db):
    # The catalog fingerprint does not cover revision rows.
    revisions = db.execute("SELECT version_num FROM main.taskboard_ext_release_proof_rev")
    require([row[0] for row in revisions] == ["0001_watch_proof"], "release proof revision")


def validator(binding, config, base, extensions, push, pilot, enrollments):
    ledger, _, _, expected, profile = binding.split(",")
    watchers = sorted(key for project in extensions for key in watcher_identity.configured(project, extensions))
    observed = [base.rstrip("/"), config["server_id"], config["api_origin"], config["client_id"],
                config["human_session_installation_id"], watchers, bool(push), bool(pilot), bool(enrollments)]
    require(sha256(json.dumps(observed).encode()).hexdigest() == profile, "profile mismatch")

    def check(db):
        require(db.in_transaction, "missing read transaction")
        identity(db.execute("PRAGMA database_list").fetchone()[2], ledger)
        require(db.execute("PRAGMA journal_mode").fetchone()[0] == "wal", "journal mode")
        require(layout(db) == expected, "schema drift")
        require([r[0] for r in db.execute("SELECT version_num FROM taskboard_schema_revision")]
                == ["0024_request_tags"], "revision")
        if expected == WATCH_PROOF_LEDGER:
            check_watch_proof(db)
        require(not db.execute("""SELECT 1 FROM board_settings
            WHERE key IN ('oidc_issuer','marketplace_server_id')""").fetchone(), "conflicting identity")
        for key in watchers:
            row = db.execute("SELECT server_id,kind,subject FROM board_principals WHERE ledger_key=?", (key,)).fetchone()
            require(row and tuple(row) == (watcher_identity.SERVER, "agent", str(uuid5(NAMESPACE_URL, key))),
                    "watcher identity")

    return check


def compare_policy(path, *, agent_usage_snapshot=None, codex_usage=None, **parsed):
    """Compare canonical parser outputs without exposing values in diagnostics."""
    from dataclasses import asdict, is_dataclass

    # Bind configured readers by path. Snapshot files rotate independently.
    # Omit disabled readers so existing policies remain valid.
    if agent_usage_snapshot is not None:
        parsed["agent_usage_snapshot"] = str(agent_usage_snapshot)
    if codex_usage is not None:
        parsed["codex_usage"] = dict(viewer_subject=codex_usage.viewer_subject,
                                     sources=[(label, str(path)) for label, path in codex_usage.sources])

    def normalize(value):
        if is_dataclass(value):
            return asdict(value)
        if isinstance(value, (set, frozenset)):
            return sorted(value)
        raise ValueError

    def unique(pairs):
        result = dict(pairs)
        if len(pairs) != len(result):
            raise ValueError
        return result

    try:
        with Path(path).open("rb") as source:
            raw = source.read(65537)
        if len(raw) > 65536:
            raise ValueError
        expected = json.loads(raw, object_pairs_hook=unique)
        # Encode both sides to distinguish booleans from integers.
        matches = json.dumps(parsed, default=normalize, sort_keys=True, allow_nan=False) == json.dumps(
            expected, sort_keys=True, allow_nan=False
        )
    except (TypeError, ValueError, OSError, RecursionError):
        raise ValueError("Retained startup refused: invalid policy input.") from None
    require(matches, "policy mismatch")
