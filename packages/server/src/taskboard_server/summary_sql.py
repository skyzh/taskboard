"""SQLite wall clocks for the opt-in public Summary sample."""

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
