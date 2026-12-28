"""Optional service check for the notification table on an existing shared board."""
import os

from taskboard_server import storage_schema
from taskboard_server.migrate import sqlite_engine, postgres_engine

OPTION = "TASKS_REQUIRE_NOTIFICATION_SCHEMA"


class Refused(ValueError):
    def __init__(self, reason):
        super().__init__(
            f"{OPTION} cannot verify extension_notifications ({reason}). "
            "Stop setup and verify the ledger, schema and known history before retrying."
        )


def require(condition, reason="unsupported layout"):
    if not condition:
        raise Refused(reason)


def configured(unsupported):
    schema = os.environ.get(OPTION)
    if schema is None:
        return None
    require(not unsupported, "unsupported service mode")
    require(schema and schema == schema.strip(), "invalid schema")
    return Existing(schema)


class Existing:
    def __init__(self, schema):
        self.schema = schema

    def require_file(self, path):
        require(self.schema == "main", "wrong schema")
        require(path.is_file(), "storage unavailable")

    def early(self, path, dsn):
        if not dsn:
            self.require_file(path)
        engine = postgres_engine(dsn) if dsn else sqlite_engine(path, readonly=True)
        try:
            with engine.connect() as connection:
                connection.exec_driver_sql(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY" if dsn else "BEGIN"
                )
                self.check(connection, "early")
        except Refused:
            raise
        except Exception:
            raise Refused("storage unavailable") from None
        finally:
            engine.dispose()

    def check(self, connection, phase):
        marker = storage_schema.notification_layout(connection, self.schema, phase=phase, require=require)
        if phase == "early":
            self.marker = marker
        elif phase != "post":
            require(marker == self.marker, "catalog changed")
