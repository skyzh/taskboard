"""Request-local SQL wall clocks for the opt-in public Summary sample."""

import sqlite3
from time import perf_counter_ns


def canonical(args):
    selection = {"project": "T"} if "project" in args else {"scope": "all"}
    expected = dict(selection, summary="true", view="active")
    if "limit" in args:
        expected["limit"] = "10"
    return args.to_dict(flat=False) == {k: [v] for k, v in expected.items()}


class Cursor(sqlite3.Cursor):
    def measure(self, name, call, *args):
        started = perf_counter_ns()
        try:
            return call(*args)
        finally:
            self.connection.clock[name] += perf_counter_ns() - started

    def execute(self, *args):
        return self.measure("execute", super().execute, *args)

    def fetchone(self):
        return self.measure("fetch", super().fetchone)

    def fetchmany(self, *args):
        return self.measure("fetch", super().fetchmany, *args)

    def fetchall(self):
        return self.measure("fetch", super().fetchall)

    def __next__(self):
        return self.measure("fetch", super().__next__)


class Connection(sqlite3.Connection):
    def cursor(self, factory=Cursor):
        return super().cursor(factory)

    def execute(self, *args):
        return self.cursor().execute(*args)


def factory(clock):
    def create(*args, **kwargs):
        started = perf_counter_ns()
        connection = Connection(*args, **kwargs)
        clock["open"] += perf_counter_ns() - started
        connection.clock = clock
        return connection
    return create


def traced_postgres(acquire, clock):
    """Count lease time, server execution and client row conversion per request."""
    from tasks_storage import Postgres

    def measure(stage, call, *args):
        start = perf_counter_ns()
        try:
            return call(*args)
        finally:
            clock[stage] += perf_counter_ns() - start

    class Rows:
        def __init__(self, cursor):
            self.cursor = cursor

        def __getattr__(self, name):
            return getattr(self.cursor, name)

        def __iter__(self):
            return self

        def __next__(self):
            return measure("fetch", next, self.cursor)

        def fetchone(self):
            return measure("fetch", self.cursor.fetchone)

        def fetchmany(self, *args):
            return measure("fetch", self.cursor.fetchmany, *args)

        def fetchall(self):
            return measure("fetch", self.cursor.fetchall)

    class Sample(Postgres):
        def execute(self, *args):
            return Rows(measure("execute", super().execute, *args))

        def prepared_read(self, *args):
            return measure("execute", super().prepared_read, *args)

    lease = measure("open", acquire)
    return Sample(connection=lease.connection, release=lease.release)
