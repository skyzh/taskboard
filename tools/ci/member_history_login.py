"""Exercise installed commands with fictional OIDC settings and a disposable ledger."""
from contextlib import closing
import os
from pathlib import Path
import selectors
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest


class LoginOrder(unittest.TestCase):
    def test_sqlite(self):
        self.exercise(None)

    @unittest.skipUnless(os.environ.get("TASKBOARD_TEST_POSTGRES_DSN"), "needs disposable PostgreSQL")
    def test_postgres(self):
        from postgres_fixture import disposable_schema
        self.exercise(disposable_schema(os.environ["TASKBOARD_TEST_POSTGRES_DSN"], self.addCleanup))

    def exercise(self, dsn):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        ledger = root / "board.sqlite"
        sessions = root / "sessions"
        config = root / "board.toml"
        config.write_text('[initial_project]\nprefix="T"\ntitle="Taskboard"\n')
        env = {
            "HOME": str(root), "TASKS_IDENTITY_PROVIDER": "oidc",
            "TASKS_PUBLIC_URL": "https://board.example.test/tasks",
            "TASKS_PORTAL_UPSTREAM_TOKEN": "fictional-test-upstream-only-123456789",
            "TASKS_OIDC_ISSUER": "https://login.example.test",
            "TASKS_OIDC_CLIENT_ID": "fixture", "TASKS_OIDC_CLIENT_SECRET": "fixture-only",
            "TASKS_OIDC_SESSION_DIR": str(sessions),
        }
        args = ["--postgres"] if dsn else ["--db", str(ledger)]
        args += ["--config", str(config)]
        expected = "main"
        if dsn:
            import psycopg
            env["TASKS_POSTGRES_DSN"] = dsn
            with psycopg.connect(dsn) as db:
                expected = db.execute("SELECT current_schema()").fetchone()[0]
        bin_dir = Path(sys.executable).parent

        def migrate(refuse=False):
            result = subprocess.run([bin_dir / "taskboard-migrate", *args, "upgrade"],
                                    cwd=root, env=env, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, int(refuse), result.stderr)
            if refuse:
                self.assertIn(b"TASKS_REQUIRE_MEMBER_SCHEMA", result.stderr)

        def start(refuse=False):
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = str(probe.getsockname()[1])
            cmd = [bin_dir / "taskboard-serve", *args, "--port", port]
            if refuse:
                result = subprocess.run(cmd, cwd=root, env=env, capture_output=True, timeout=20)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"TASKS_REQUIRE_MEMBER_SCHEMA", result.stderr)
                return
            with subprocess.Popen(cmd, cwd=root, env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT) as server, selectors.DefaultSelector() as ready:
                try:
                    ready.register(server.stdout, selectors.EVENT_READ)
                    output = b""
                    while b"Taskboard at " not in output:
                        self.assertTrue(ready.select(20), output)
                        chunk = os.read(server.stdout.fileno(), 8192)
                        self.assertTrue(chunk, output)
                        output += chunk
                finally:
                    server.kill()
                    server.wait(timeout=10)

        def inventory():
            return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in sessions.iterdir()}

        migrate()
        self.assertFalse(sessions.exists())
        env["TASKS_REQUIRE_MEMBER_SCHEMA"] = expected
        migrate()
        start()
        self.assertTrue((sessions / "oidc-sessions.sqlite3").is_file())
        auto = config.read_text()
        validate = auto + '[schema]\nstartup="validate-only"\n'
        config.write_text(validate)
        start()
        with closing(psycopg.connect(dsn) if dsn else sqlite3.connect(ledger)) as db:
            db.execute("DROP TABLE inbox_wake_members" + (" CASCADE" if dsn else ""))
            db.commit()
        for present in (True, False):
            if not present:
                sessions.rename(root / "previous")
            before = inventory() if present else None
            for mode in (auto, validate):
                config.write_text(mode)
                start(refuse=True)
                migrate(refuse=True)
                self.assertEqual(sessions.exists(), present)
                if present:
                    self.assertEqual(inventory(), before)


if __name__ == "__main__":
    unittest.main()
