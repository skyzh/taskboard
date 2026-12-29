"""Inspect actual PostgreSQL reads with the same parameters as the fixture."""

from unittest.mock import patch


def query_plan(db, read, marker):
    with patch.object(db, "execute", wraps=db.execute) as executed:
        result = read()
    query = next(call.args for call in reversed(executed.call_args_list) if marker in call.args[0])
    plan = db.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + query[0], *query[1:]).fetchone()[0]
    return result, list(nodes(plan[0]["Plan"]))


def nodes(plan):
    yield {key: value for key, value in plan.items() if key in (
        "Node Type", "Index Name", "Alias", "Relation Name", "Actual Loops", "Actual Rows", "Rows Removed by Filter",
    )}
    for child in plan.get("Plans", []):
        yield from nodes(child)
