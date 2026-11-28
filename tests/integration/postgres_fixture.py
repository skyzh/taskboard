"""Isolate deployment replays in separate schemas of the disposable CI database."""

from uuid import uuid4


def disposable_schema(database, cleanup):
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    schema = f"deployment_{uuid4().hex}"
    admin = psycopg.connect(database, autocommit=True)
    cleanup(admin.close)
    admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    cleanup(admin.execute, sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
    return make_conninfo(database, options=f"-c search_path={schema}")
