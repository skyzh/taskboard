"""Refuse new engine bypasses, including those hidden behind import aliases."""

import argparse
import ast
from collections import Counter
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[2]
WORKERS = {
    "job_host", "workers", "ready_signal", "merge_signal", "goal_wake",
    "ready_checkpoint", "sender_schedule", "managed_ready", "managed_ready_operator",
    "managed_ready_service",
}
STORAGE = {
    "packages/server/src/tasks_storage.py", "packages/server/src/tasks_storage_import.py",
    "packages/server/src/taskboard_server/migrate.py", "packages/server/src/taskboard_server/startup_schema.py",
}
ENGINE = re.compile(r"postgres|sqlite|\bdsn\b", re.I)
REFUSAL = re.compile(r"unsupported|not supported|not available|unavailable|only|requires? (?:a )?SQLite", re.I)


def imports(tree):
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                names[item.asname or item.name.split('.')[0]] = item.name if item.asname else item.name.split('.')[0]
        elif isinstance(node, ast.ImportFrom):
            for item in node.names:
                names[item.asname or item.name] = f"{node.module}.{item.name}"
    return names


def findings(path, source):
    tree = ast.parse(source, filename=path)
    aliases = imports(tree)
    tests = path.startswith("tests/") or "/tests/" in path or Path(path).name.startswith("test_")
    worker = Path(path).stem in WORKERS or Path(path).stem.endswith("_worker")
    for node in ast.walk(tree):
        if tests:
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(ast.unparse(t).split(".")[-1] in {"sqlite_only", "backend_matrix"} for t in targets):
                    if isinstance(node.value, ast.Dict):
                        for key, value in zip(node.value.keys, node.value.values):
                            yield key or value, "engine-specific selection"
                    elif not (isinstance(node.value, ast.Constant) and node.value.value is True):
                        yield node, "engine-specific selection"
            for decorator in getattr(node, "decorator_list", []):
                name = ast.unparse(decorator)
                if aliases.get(name, name).split(".")[-1] == "expectedFailure":
                    yield decorator, "test bypass"
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "load_tests":
                yield node, "custom discovery"
        elif (isinstance(node, ast.If) and path not in STORAGE
              and any(ENGINE.search(part.id if isinstance(part, ast.Name) else part.attr)
                      for part in ast.walk(node.test) if isinstance(part, (ast.Name, ast.Attribute)))
              and not (isinstance(node.test, ast.UnaryOp) and isinstance(node.test.op, ast.Not)
                       and isinstance(node.test.operand, (ast.Name, ast.Attribute)))):
            for branch in (node.body, node.orelse):
                for stmt in branch:
                    if isinstance(stmt, ast.Raise) or (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
                                                      and ast.unparse(stmt.value.func).endswith(".error")):
                        yield node.test, "backend refusal"
        if not isinstance(node, ast.Call):
            continue
        first, dot, tail = ast.unparse(node.func).partition(".")
        name = aliases.get(first, first) + dot + tail
        if tests:
            if name.split(".")[-1] in {"skip", "skipTest", "skipIf", "skipUnless", "SkipTest", "expectedFailure"}:
                yield node, "test bypass"
        elif name in {"sqlite3.connect", "sqlite3.dbapi2.connect", "sqlite3.Connection"} and path not in STORAGE:
            yield node, "SQLite outside storage"
        elif worker and (name in {"psycopg.connect", "psycopg2.connect", "sqlalchemy.create_engine"}
                         or name.split(".")[-1] in {"open_sqlite", "Postgres", "sqlite_engine", "postgres_engine"}):
            yield node, "worker opens database"
        elif any(isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                 and ENGINE.search(arg.value) and REFUSAL.search(arg.value) for arg in node.args):
            if name.endswith(("Error", ".error", ".abort")):
                yield node, "unsupported backend"


def additions(path, old, new):
    # Compare individual syntax nodes, not counts by file. Moving a violation
    # between files or replacing an old bypass with a different one must fail.
    known = Counter((kind, ast.dump(node)) for node, kind in findings(path, old))
    for node, kind in findings(path, new):
        key = kind, ast.dump(node)
        if known[key]:
            known[key] -= 1
        else:
            yield f"{path}:{node.lineno}: {kind}"


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT).decode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    base = git("rev-parse", "--verify", parser.parse_args().base + "^{commit}").strip()
    paths = git("diff", "--no-renames", "--name-only", "--diff-filter=AM", "-z", base, "HEAD",
                "--", "packages", "tests", "tools").split("\0")
    previous = set(git("ls-tree", "-rz", "--name-only", base).split("\0"))
    errors = []
    for path in paths:
        if path.endswith(".py"):
            if path not in previous and Path(path).name.startswith("test_"):
                from tools.checkout import TEST_DIRS
                if str(Path(path).parent) not in TEST_DIRS:
                    errors.append(f"{path}: unregistered test file outside discovery roots")
            old = git("show", f"{base}:{path}") if path in previous else ""
            errors.extend(additions(path, old, git("show", f"HEAD:{path}")))
    for error in errors:
        print(error)
    return bool(errors)


if __name__ == "__main__":
    raise SystemExit(main())
