"""Refuse new engine bypasses, including those hidden behind import aliases."""

import argparse
import ast
from collections import Counter
from pathlib import Path
import re
import subprocess

from tools.checkout import RETAINED_OPERATOR, TEST_DIRS, retained_operator_registered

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


# Review the exact local file operation. These are separate client state,
# read-only conversion inputs and fenced offline checks, never worker leases.
PRIVATE_RUNTIME = "packages/server/src/taskboard_server/private_runtime.py"
LOCAL_FILES = {
    # The dedicated session store owns a single locked, existing handle.
    PRIVATE_RUNTIME: ("private_store", "sqlite3.connect(location.as_uri() + '?mode=rw', uri=True, check_same_thread=False)"),
    "packages/cli/src/taskboard_cli/create_action.py": ("create", "sqlite3.connect(folder / 'actions.sqlite')"),
    "packages/server/src/raft_sessions.py": ("import_legacy", "sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)"),
    "packages/server/src/taskboard_server/worker_import.py": (
        "import_worker", "sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)"),
    "tools/release/release_storage.py": ("admitted_schema", "sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)"),
    "tools/release/writer_fence.py": ("fingerprint", "sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=0)"),
}


def local_file_call(path, tree):
    if path in LOCAL_FILES:
        function, expected = LOCAL_FILES[path]
        for definition in ast.walk(tree):
            if isinstance(definition, ast.FunctionDef) and definition.name == function:
                for node in ast.walk(definition):
                    if isinstance(node, ast.Call) and ast.unparse(node) == expected:
                        return node


def release_test_registered(path, workflow):
    if path == RETAINED_OPERATOR:
        return retained_operator_registered(workflow)
    if not path.startswith("tools/release/"):
        return False
    name = re.escape(Path(path).stem)
    # Match an explicit invocation, not a comment, file check or job title.
    return any(re.search(rf"(?<![\w-]){name}(?:\.py)?(?![\w-])", line)
               for line in workflow_commands(workflow))


def workflow_commands(workflow):
    block = None
    for raw in workflow.splitlines():
        line = raw.partition("#")[0].rstrip()
        if not line:
            continue
        indent = len(line) - len(line.lstrip())
        if block is not None and indent <= block:
            block = None
        if line.strip().startswith("run:"):
            line = line.strip()[4:].strip()
            if line in {"|", ">", "|-", ">-"}:
                block = indent
                continue
        elif block is None:
            continue
        if not line.strip().startswith(("test ", "echo ", "printf ")):
            yield line


def findings(path, source):
    tree = ast.parse(source, filename=path)
    aliases = imports(tree)
    local_call = local_file_call(path, tree)
    tests = path.startswith("tests/") or "/tests/" in path or (Path(path).name.startswith("test") and path != "tools/test_python.py")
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
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                for statement in node.body:
                    if isinstance(statement, ast.If) and ENGINE.search(ast.unparse(statement.test)):
                        for branch in (statement.body, statement.orelse):
                            if branch and isinstance(branch[0], ast.Return):
                                yield statement.test, "backend early return"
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
                        # Selecting two databases, missing connection options and
                        # isolated mode conflicts are configuration validation.
                        condition = ast.unparse(node.test)
                        if path == PRIVATE_RUNTIME and isinstance(stmt, ast.Raise) and ast.unparse(stmt.exc) in {
                            "ValueError(f'Select exactly one of {FILE} and {DSN}.')",
                            "ValueError('Choose a private store matching the login service and board engine.')",
                            "ValueError('Keep private sessions separate from the board.')",
                        }:
                            continue
                        if condition not in {
                            "postgres_dsn and database is not None",
                            "postgres_runtime is not None and (marketplace or local_readonly)",
                            "args.postgres and (not args.shared_outbox)",
                            "args.postgres and (not os.environ.get('TASKS_POSTGRES_DSN'))",
                            "args.backend != 'sqlite' and (not dsn)",
                        }:
                            yield node.test, "backend refusal"
        if not isinstance(node, ast.Call):
            continue
        first, dot, tail = ast.unparse(node.func).partition(".")
        name = aliases.get(first, first) + dot + tail
        if tests:
            if (path == RETAINED_OPERATOR and name == "unittest.skipUnless"
                    and ast.unparse(node) == "unittest.skipUnless(sys.platform == 'linux', 'requires disposable Linux')"):
                # The dedicated Linux job fails on any actual skip.
                continue
            if name.split(".")[-1] in {"skip", "skipTest", "skipIf", "skipUnless", "SkipTest", "expectedFailure"}:
                yield node, "test bypass"
        elif name in {"sqlite3.connect", "sqlite3.dbapi2.connect", "sqlite3.Connection"} and path not in STORAGE:
            if node is not local_call:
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
                "--", "*.py").split("\0")
    previous = set(git("ls-tree", "-rz", "--name-only", base).split("\0"))
    workflow = git("show", "HEAD:.github/workflows/ci.yml")
    errors = []
    for path in paths:
        if path.endswith(".py"):
            if path not in previous and Path(path).name.startswith("test"):
                if str(Path(path).parent) not in TEST_DIRS and not release_test_registered(path, workflow):
                    errors.append(f"{path}: unregistered test file outside discovery roots")
            old = git("show", f"{base}:{path}") if path in previous else ""
            errors.extend(additions(path, old, git("show", f"HEAD:{path}")))
    for error in errors:
        print(error)
    return bool(errors)


if __name__ == "__main__":
    raise SystemExit(main())
