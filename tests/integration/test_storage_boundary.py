"""Keep ledger dialect choices out of feature code on both sides of the API."""

import ast
import re
from unittest import TestCase

from tools.checkout import ROOT


# These modules implement storage, bootstrap/import or schema verification.
STORAGE = {
    "tasks_storage.py", "tasks_storage_import.py", "taskboard_server/storage_schema.py",
    "taskboard_server/migrate.py", "taskboard_server/startup_schema.py",
    "taskboard_server/postgres_runtime.py", "taskboard_server/sqlite_runtime.py", "taskboard_server/summary_sql.py",
}
DIALECT_SQL = re.compile(
    r"\b(?:INDEXED BY|FOR UPDATE|pg_constraint|pg_attribute|pragma_table_info|jsonb_exists|pragma_foreign_key_list|plpgsql)\b"
    r"|\b(?:json_(?:extract|type|array_length|each|tree|valid)|jsonb_(?:typeof|array_length))\s*\("
    r"|\bCOLLATE\s+NOCASE\b", re.I,
)


def violations(source):
    tree = ast.parse(source)
    drivers = {"Postgres"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "tasks_storage":
            drivers.update(item.asname or item.name for item in node.names if item.name == "Postgres")
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in ("isinstance", "issubclass") and len(node.args) == 2):
            for part in ast.walk(node.args[1]):
                if isinstance(part, ast.Name) and part.id in drivers:
                    yield node.lineno, "concrete ledger type"
                if isinstance(part, ast.Attribute) and (
                    part.attr == "Postgres" or ast.unparse(part) in {"sqlite3.Connection", "sqlite3.IntegrityError"}
                ):
                    yield node.lineno, "concrete ledger type"
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "create_function":
            yield node.lineno, "driver function registration"
        if isinstance(node, ast.Compare) and any(
            isinstance(part, ast.Attribute) and part.attr == "dialect" for part in ast.walk(node)
        ):
            yield node.lineno, "ledger dialect comparison"
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if match := DIALECT_SQL.search(node.value):
                yield node.lineno, match[0]


class StorageBoundaryTest(TestCase):
    def test_ledger_choices_stay_in_storage(self):
        findings = []
        for package in ("server", "cli", "client"):
            root = ROOT / "packages" / package / "src"
            for path in sorted(root.rglob("*.py")):
                name = path.relative_to(root).as_posix()
                if package == "server" and (name in STORAGE or name.startswith("taskboard_server/migrations/")):
                    continue
                for line, detail in violations(path.read_text(encoding="utf-8")):
                    findings.append(f"{package}/{name}:{line} {detail}")
        self.assertEqual(findings, [])

    def test_release_tools_do_not_add_file_only_ledger_calls(self):
        # Existing release paths still require an identity and backup contract.
        # Lower these ceilings as operations move behind storage.
        limits = {
            "fallback_worker.py": 2,  # Includes a private journal.
            "release_plan.py": 1, "select_fallback.py": 1,
            # SQLite-only SRE-509 generation pins, pre-import validation and backup fingerprint.
            "managed_start.py": 1, "release_storage.py": 1, "writer_fence.py": 2,
            "operator_deploy.py": 1, "release_observation.py": 1, "release_slots.py": 1,
        }
        for path in sorted((ROOT / "tools" / "release").rglob("*.py")):
            if path.name.startswith("test_"):
                continue
            nodes = list(ast.walk(ast.parse(path.read_text(encoding="utf-8"))))
            connections = sum(isinstance(n, ast.Call) and ast.unparse(n.func) == "sqlite3.connect"
                              for n in nodes)
            flags = [n.value for n in nodes if isinstance(n, ast.Constant) and isinstance(n.value, str)]
            forced = 0 if "--postgres" in flags else flags.count("--db")
            self.assertLessEqual(connections + forced, limits.get(path.name, 0), path.name)

    def test_guard_distinguishes_mentions_from_branches(self):
        self.assertFalse(list(violations('message = "Use SQLite or PostgreSQL"')))
        for example in (
            "isinstance(db, tasks_storage.Postgres)",
            "from tasks_storage import Postgres as Driver\nisinstance(db, Driver)",
            "isinstance(db, sqlite3.Connection)",
            'self.db.create_function("matches_task_search", 6, matches)',
            'db.dialect.name == "postgresql"',
            'db.execute("SELECT * FROM pragma_table_info(?)")',
            'db.execute("SELECT attname FROM pg_attribute")',
            'db.execute("SELECT JSON_EXTRACT (metadata, ?)")',
            'statement = f"SELECT json_type({column}, ?)"',
            'statement = "SELECT json_array_length(links) FROM json_each(members)"',
            'statement = "ORDER BY name COLLATE NOCASE"',
            'statement = f"SELECT * FROM {table} FOR UPDATE"',
        ):
            with self.subTest(example=example):
                self.assertTrue(list(violations(example)))
