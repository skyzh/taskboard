"""Stage or remove the optional Activity search index outside server startup."""

import argparse

from taskboard_server.activity_candidates import EXPRESSION


NAME = "events_activity_candidates_v1"


def definition(db, index, table):
    return db.execute("""
        SELECT i.indisvalid, i.indrelid = to_regclass(%s), am.amname, i.indclass::text,
               pg_get_expr(i.indexprs, i.indrelid), i.indnatts, i.indpred IS NULL, i.indkey::text
        FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
        JOIN pg_am am ON am.oid = c.relam WHERE i.indexrelid = to_regclass(%s)
    """, (table, index)).fetchone()


def stage(db, operation):
    from psycopg import sql

    schema = db.execute("SELECT current_schema()").fetchone()[0]
    index = sql.Identifier(schema, NAME)
    qualified = index.as_string(db)
    existing = definition(db, qualified, "events")
    if not existing and operation == "undo":
        return "absent"
    spec = f"USING gin (({EXPRESSION}) gin_trgm_ops)"
    if existing:
        # Let this server deparse the expected expression too. Never remove a
        # similarly named index on another table, column or partial predicate.
        with db.transaction():
            db.execute("CREATE TEMP TABLE activity_probe (LIKE events) ON COMMIT DROP")
            db.execute(f"CREATE INDEX activity_expected ON activity_probe {spec}")
            expected = definition(db, "pg_temp.activity_expected", "pg_temp.activity_probe")
            if existing[1:] != expected[1:]:
                raise ValueError("Unexpected Activity index definition. Left unchanged.")
        if operation == "prebuild" and existing[0]:
            return "ready"
        db.execute(sql.SQL("DROP INDEX CONCURRENTLY {}").format(index))
        if operation == "undo":
            return "removed"
    db.execute(sql.SQL(f"CREATE INDEX CONCURRENTLY {NAME} ON {{}} {spec}").format(
        sql.Identifier(schema, "events")))
    return "built"


def main():
    import psycopg

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["prebuild", "undo"])
    args = parser.parse_args()
    with psycopg.connect(autocommit=True) as db:
        print(stage(db, args.operation))


if __name__ == "__main__":
    main()
