"""Read a live database's structure into a :class:`~dbsight.model.Schema`.

Introspection goes through SQLAlchemy's inspector, so any database with a
SQLAlchemy dialect works (PostgreSQL, MySQL/MariaDB, SQLite, SQL Server,
Oracle, ...). dbsight only *reads* catalog metadata: it never touches your
data, except for the optional row-count statistics.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Iterable

from .model import Column, ForeignKey, Index, Schema, Table


class IntrospectionError(RuntimeError):
    pass


DRIVER_HINTS = {
    "postgresql": "'psycopg[binary]'  (or: pip install 'dbsight[postgres]')",
    "mysql": "pymysql  (or: pip install 'dbsight[mysql]'), and use a mysql+pymysql:// URL",
    "mariadb": "pymysql, and use a mariadb+pymysql:// URL",
    "mssql": "pyodbc  (plus Microsoft's ODBC driver)",
    "oracle": "oracledb, and use an oracle+oracledb:// URL",
}


def _type_name(col_type) -> str:
    try:
        return str(col_type)
    except Exception:  # some dialect-specific types cannot be compiled generically
        return type(col_type).__name__.upper()


def _with_installed_driver(url: str) -> str:
    """``postgresql://`` and ``mysql://`` mean different default drivers depending on
    the SQLAlchemy version. If the URL names no driver, pick one that is installed."""
    import importlib.util

    candidates = {
        "postgresql": [("psycopg", "psycopg"), ("psycopg2", "psycopg2")],
        "postgres": [("psycopg", "psycopg"), ("psycopg2", "psycopg2")],
        "mysql": [("MySQLdb", "mysqldb"), ("pymysql", "pymysql")],
        "mariadb": [("MySQLdb", "mysqldb"), ("pymysql", "pymysql")],
    }
    scheme, sep, rest = url.partition("://")
    if not sep or "+" in scheme or scheme not in candidates:
        return url
    base = "postgresql" if scheme == "postgres" else scheme
    for module, driver in candidates[scheme]:
        if importlib.util.find_spec(module) is not None:
            return f"{base}+{driver}://{rest}"
    return f"{base}://{rest}"


def _excluded(name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatch(name, p) for p in patterns)


def introspect(
    url: str,
    schemas: list[str] | None = None,
    exclude: list[str] | None = None,
    stats: bool = True,
) -> Schema:
    """Connect to ``url`` and return the reflected schema.

    :param schemas: database schemas to read (default: the connection's default schema).
    :param exclude: glob patterns of table names to skip, e.g. ``["tmp_*", "django_*"]``.
    :param stats: also collect (estimated, when available) row counts.
    """
    try:
        from sqlalchemy import create_engine, inspect, text
        from sqlalchemy.engine import make_url
    except ImportError as exc:  # pragma: no cover
        raise IntrospectionError("SQLAlchemy is required: pip install sqlalchemy") from exc

    exclude = exclude or []
    url = _with_installed_driver(url)
    try:
        engine = create_engine(url)
    except ModuleNotFoundError as exc:
        backend = make_url(url).get_backend_name()
        hint = DRIVER_HINTS.get(backend, f"the Python driver for {backend}")
        raise IntrospectionError(f"Missing database driver ({exc.name}). Install it with: pip install {hint}") from exc
    except Exception as exc:
        raise IntrospectionError(f"Invalid database URL: {exc}") from exc

    try:
        with engine.connect() as conn:
            insp = inspect(conn)
            default_schema = insp.default_schema_name
            target_schemas = schemas or [default_schema]
            tables: list[Table] = []

            for schema_name in target_schemas:
                # Tables of the default schema get unqualified ids ("users"),
                # others get "schema.table" ids.
                qualifier = None if schema_name in (None, default_schema) else schema_name
                query_schema = None if qualifier is None else schema_name
                names = [n for n in sorted(insp.get_table_names(schema=query_schema)) if not _excluded(n, exclude)]
                if names:
                    tables.extend(_reflect_tables(insp, names, query_schema, qualifier, default_schema))

            database = make_url(url).database
            if engine.dialect.name == "sqlite" and database:
                database = database.replace("\\", "/").rsplit("/", 1)[-1]
            schema = Schema(tables=tables, dialect=engine.dialect.name, database=database)
            if stats:
                _collect_row_counts(conn, schema, default_schema, text)
            return schema
    except IntrospectionError:
        raise
    except Exception as exc:
        raise IntrospectionError(f"Could not read database: {exc}") from exc
    finally:
        engine.dispose()


def _multi(insp, method: str, names: list[str], schema, default):
    """Batched reflection (one catalog query for all tables instead of one per
    table, a huge win over the network). Returns {table_name: result}."""
    try:
        res = getattr(insp, method)(schema=schema, filter_names=names)
    except NotImplementedError:
        return {}
    return {key[1]: val for key, val in res.items()} if res else {}


def _index_from_reflection(ix: dict) -> Index | None:
    names = list(ix.get("column_names") or [])
    exprs = list(ix.get("expressions") or [])
    cols = []
    for i, name in enumerate(names):
        if name is not None:
            cols.append(name)
        else:  # expression part, e.g. lower(email): kept as "(...)" so it never matches a column
            expr = exprs[i] if i < len(exprs) else "?"
            cols.append(expr if expr.startswith("(") else f"({expr})")
    if not cols:
        return None
    opts = ix.get("dialect_options") or {}
    where = next((v for k, v in opts.items() if k.endswith("_where") and v), None)
    method = next((v for k, v in opts.items() if k.endswith("_using") and v), None)
    include = next((list(v) for k, v in opts.items() if k.endswith("_include") and v), [])
    return Index(
        name=ix.get("name"),
        columns=cols,
        unique=bool(ix.get("unique")),
        where=str(where) if where is not None else None,
        method=str(method).lower() if method else None,
        include=include,
    )


def _reflect_tables(insp, names: list[str], query_schema, qualifier, default_schema) -> list[Table]:
    args = (names, query_schema, default_schema)
    all_cols = _multi(insp, "get_multi_columns", *args)
    all_pks = _multi(insp, "get_multi_pk_constraint", *args)
    all_fks = _multi(insp, "get_multi_foreign_keys", *args)
    all_ixs = _multi(insp, "get_multi_indexes", *args)
    all_ucs = _multi(insp, "get_multi_unique_constraints", *args)
    all_comments = _multi(insp, "get_multi_table_comment", *args)

    tables = []
    for tname in names:
        pk_cols = list((all_pks.get(tname) or {}).get("constrained_columns") or [])
        columns = [
            Column(
                name=c["name"],
                type=_type_name(c["type"]),
                nullable=bool(c.get("nullable", True)),
                primary_key=c["name"] in pk_cols,
                default=str(c["default"]) if c.get("default") is not None else None,
                comment=c.get("comment"),
            )
            for c in all_cols.get(tname) or []
        ]

        fks = []
        for fk in all_fks.get(tname) or []:
            ref_schema = fk.get("referred_schema")
            if ref_schema in (None, default_schema):
                ref_schema = None
            ref_id = f"{ref_schema}.{fk['referred_table']}" if ref_schema else fk["referred_table"]
            opts = fk.get("options") or {}
            fks.append(
                ForeignKey(
                    name=fk.get("name"),
                    columns=list(fk["constrained_columns"]),
                    ref_table=ref_id,
                    ref_columns=list(fk["referred_columns"]),
                    on_delete=opts.get("ondelete"),
                    on_update=opts.get("onupdate"),
                )
            )

        indexes = [ix for ix in map(_index_from_reflection, all_ixs.get(tname) or []) if ix]
        # UNIQUE constraints are backed by an index in every major database, but some
        # dialects report them separately from get_indexes().
        for uc in all_ucs.get(tname) or []:
            cols = list(uc.get("column_names") or [])
            if cols and not any(ix.columns == cols and ix.where is None for ix in indexes):
                indexes.append(Index(name=uc.get("name"), columns=cols, unique=True))

        tables.append(
            Table(
                name=tname,
                schema=qualifier,
                columns=columns,
                primary_key=pk_cols,
                foreign_keys=fks,
                indexes=indexes,
                comment=(all_comments.get(tname) or {}).get("text"),
            )
        )
    return tables


def _collect_row_counts(conn, schema: Schema, default_schema, text) -> None:
    """Fill ``row_count``. Uses catalog estimates where the database keeps them
    (cheap even on huge tables) and ``COUNT(*)`` only for SQLite."""
    dialect = schema.dialect
    try:
        if dialect == "postgresql":
            # reltuples is -1 until the table is first analyzed. n_live_tup is only a
            # fallback when positive: it reads 0 after a statistics reset even for
            # populated tables, and "0 rows" would wrongly suggest a dead table.
            rows = conn.execute(
                text(
                    "SELECT n.nspname, c.relname, "
                    "COALESCE(NULLIF(c.reltuples, -1)::bigint, NULLIF(s.n_live_tup, 0)), "
                    "COALESCE(s.seq_scan, 0) + COALESCE(s.idx_scan, 0) + COALESCE(s.n_tup_ins, 0) "
                    "+ COALESCE(s.n_tup_upd, 0) + COALESCE(s.n_tup_del, 0), "
                    "COALESCE(s.seq_scan, 0) + COALESCE(s.idx_scan, 0) "
                    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid "
                    "WHERE c.relkind IN ('r', 'p')"
                )
            )
            counts, activity, reads = {}, {}, {}
            for nsp, rel, est, act, rd in rows:
                key = rel if nsp == default_schema else f"{nsp}.{rel}"
                counts[key] = None if est is None or est < 0 else int(est)
                activity[key] = int(act) if act is not None else None
                reads[key] = int(rd) if rd is not None else None
            # Indexes backing a primary key, unique or exclusion constraint are left
            # without a scan count: they enforce something, so "unused" doesn't apply.
            rows = conn.execute(
                text(
                    "SELECT s.schemaname, s.relname, s.indexrelname, s.idx_scan, "
                    "EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conindid = s.indexrelid "
                    "AND k.contype IN ('p', 'u', 'x')) "
                    "FROM pg_stat_user_indexes s"
                )
            )
            scans = {}
            for nsp, rel, ixname, n, constraint in rows:
                key = rel if nsp == default_schema else f"{nsp}.{rel}"
                if n is not None and not constraint:
                    scans[(key, ixname)] = int(n)
            age = conn.execute(
                text(
                    "SELECT EXTRACT(EPOCH FROM now() - stats_reset) / 86400 "
                    "FROM pg_stat_database WHERE datname = current_database()"
                )
            ).scalar()
            schema.stats_days = round(float(age), 1) if age is not None else None
            for t in schema.tables:
                t.row_count = counts.get(t.id)
                t.activity = activity.get(t.id)
                t.reads = reads.get(t.id)
                for ix in t.indexes:
                    ix.scans = scans.get((t.id, ix.name))
        elif dialect in ("mysql", "mariadb"):
            rows = conn.execute(
                text("SELECT TABLE_SCHEMA, TABLE_NAME, TABLE_ROWS FROM information_schema.TABLES")
            )
            counts = {}
            for sch, name, est in rows:
                key = name if sch == default_schema else f"{sch}.{name}"
                counts[key] = None if est is None else int(est)
            for t in schema.tables:
                t.row_count = counts.get(t.id)
        elif dialect == "sqlite":
            for t in schema.tables:
                quoted = t.name.replace('"', '""')
                t.row_count = conn.execute(text(f'SELECT COUNT(*) FROM "{quoted}"')).scalar()
    except Exception:
        # Statistics are a bonus; never fail the whole run because of them.
        conn.rollback()
        schema.stats_days = None
        for t in schema.tables:
            t.row_count = None
            t.activity = None
            t.reads = None
            for ix in t.indexes:
                ix.scans = None
