"""Request stores for PostgreSQL preview and Marketplace boards."""

from contextlib import closing, contextmanager
from hashlib import sha256

from psycopg import sql
from psycopg.conninfo import make_conninfo, conninfo_to_dict

from tasks_storage import Postgres


class PreviewRead(Postgres):
    @contextmanager
    def read(self):
        # The imported snapshot already covers the whole request.
        yield self


class Preview:
    """Keep the exported snapshot alive until the local preview closes."""

    def __init__(self, dsn):
        self.dsn = dsn
        self.owner = Postgres(dsn)
        try:
            self.owner.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            self.snapshot = self.owner.execute("SELECT pg_export_snapshot()").fetchone()[0]
            if not self.owner.has_table("tasks"):
                raise ValueError("Select an initialized PostgreSQL ledger.")
        except BaseException:
            self.cleanup()
            raise

    def acquire(self):
        db = PreviewRead(self.dsn)
        try:
            db.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            db.execute("SET TRANSACTION SNAPSHOT ?", (self.snapshot,))
            return db
        except BaseException:
            db.close()
            raise

    def cleanup(self):
        self.owner.close()


def tenant_schema(parent, server):
    return "market_" + sha256(f"{parent}:{server}".encode()).hexdigest()[:48]


def tenant_store(dsn, server, initialize, prepare, marker, initial_project):
    """Scope each installation to a schema, never fall back to the default ledger."""
    with closing(Postgres(dsn)) as admin:
        parent = admin.execute("SELECT current_schema()").fetchone()[0]
        if not parent:
            raise ValueError("Marketplace requires a base schema.")
        schema = tenant_schema(parent, server)
        exists = admin.execute("SELECT to_regnamespace(?)", (schema,)).fetchone()[0]
        options = conninfo_to_dict(dsn).get("options", "")
        scoped = make_conninfo(dsn, options=f"{options} -csearch_path={schema}")
        if not exists:
            if not initialize:
                raise ValueError("Restore the initialized Marketplace ledger.")
            if initial_project is None:
                import tasks_projects as projects
                raise ValueError(projects.INITIAL_PROJECT_REQUIRED)
            admin.connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        else:
            with closing(Postgres(scoped)) as db:
                if marker(db) != server:
                    raise ValueError("Marketplace ledger binding mismatch.")
        if initialize:
            prepare(scoped)
        return scoped
