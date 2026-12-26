# Optional PostgreSQL Activity index

An operator can stage this index before deploying the search change. Use the server package with its PostgreSQL extra, standard libpq connection settings and the board schema first in the search path. Check the database name and schema, available disk and write load before starting. The database owner must have enabled pg_trgm in a visible schema. The commands require table ownership and temporary table access. Run one operation at a time.

```sh
python -m taskboard_server.activity_index prebuild
python -m taskboard_server.activity_index undo
```

Prebuild creates events_activity_candidates_v1 concurrently. A retry keeps a valid index and replaces an interrupted build concurrently. Undo removes only the matching staged index. Neither operation modifies the extension, changes the serving build or runs during startup. Use a forward fix for a serving development build. Reads remain available during either operation. Expect extra CPU, disk use and write traffic during construction. Long transactions can delay completion. Inspect pg_stat_progress_create_index and pg_index.indisvalid before retrying.

The index narrows literal candidates. Short terms without a three-character ASCII word fragment and exact source links retain the exhaustive path. Potential Unicode folds, escaped context, replaced answers and legacy labels receive the full application check. Measure selectivity on representative data before staging, since frequent words and a high fraction of non-ASCII rows reduce savings.

For a disposable database with pg_trgm in public, set TASKBOARD_TEST_POSTGRES_DSN and run from the checkout with the PostgreSQL extra installed.

```sh
PYTHONPATH=packages/server/src:packages/client/src:tests/integration python tools/ci/activity_index.py
python tools/test_python.py --backend postgres test_tasks_typed_search
```

The first replay interrupts its own concurrent build during an open writer transaction, searches before retry and after removal, and checks that an unrelated same-name index survives. The second compares rendered pages against exhaustive reads on populated public and restricted projects.
