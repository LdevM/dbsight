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
                _collect_stats(conn, schema, default_schema, text)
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


def _collect_stats(conn, schema: Schema, default_schema, text) -> None:
    """Fill row counts, usage counters and sizes on disk. Uses catalog estimates where
    the database keeps them (cheap even on huge tables) and ``COUNT(*)`` only for SQLite."""
    dialect = schema.dialect
    try:
        if dialect == "postgresql":
            _postgres_stats(conn, schema, default_schema, text)
        elif dialect in ("mysql", "mariadb"):
            _mysql_stats(conn, schema, default_schema, text)
        elif dialect == "sqlite":
            for t in schema.tables:
                quoted = t.name.replace('"', '""')
                t.row_count = conn.execute(text(f'SELECT COUNT(*) FROM "{quoted}"')).scalar()
    except Exception:
        # Statistics are a bonus; never fail the whole run because of them.
        conn.rollback()
        schema.stats_days = None
        for t in schema.tables:
            t.row_count = t.activity = t.reads = None
            t.total_bytes = t.index_bytes = None
            for ix in t.indexes:
                ix.scans = ix.size_bytes = None
    if dialect == "sqlite":
        _sqlite_sizes(conn, schema, text)


def _key(nsp: str, rel: str, default_schema) -> str:
    return rel if nsp == default_schema else f"{nsp}.{rel}"


def _postgres_stats(conn, schema: Schema, default_schema, text) -> None:
    # Only the schemas being read: sizing every relation of a big catalog costs time.
    nsps = sorted({t.schema or default_schema for t in schema.tables})
    # reltuples is -1 until the table is first analyzed. n_live_tup is only a
    # fallback when positive: it reads 0 after a statistics reset even for
    # populated tables, and "0 rows" would wrongly suggest a dead table.
    # A partitioned table has no storage of its own: its size is its partitions'.
    rows = conn.execute(
        text(
            "SELECT n.nspname, c.relname, "
            "COALESCE(NULLIF(c.reltuples, -1)::bigint, NULLIF(s.n_live_tup, 0)), "
            "COALESCE(s.seq_scan, 0) + COALESCE(s.idx_scan, 0) + COALESCE(s.n_tup_ins, 0) "
            "+ COALESCE(s.n_tup_upd, 0) + COALESCE(s.n_tup_del, 0), "
            "COALESCE(s.seq_scan, 0) + COALESCE(s.idx_scan, 0), "
            "CASE WHEN c.relkind = 'p' THEN (SELECT SUM(pg_total_relation_size(p.relid)) "
            "FROM pg_partition_tree(c.oid) p) ELSE pg_total_relation_size(c.oid) END, "
            "CASE WHEN c.relkind = 'p' THEN (SELECT SUM(pg_indexes_size(p.relid)) "
            "FROM pg_partition_tree(c.oid) p) ELSE pg_indexes_size(c.oid) END "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid "
            "WHERE c.relkind IN ('r', 'p') AND n.nspname = ANY(:nsps)"
        ),
        {"nsps": nsps},
    )
    counts, activity, reads, sizes = {}, {}, {}, {}
    for nsp, rel, est, act, rd, total, idx in rows:
        key = _key(nsp, rel, default_schema)
        counts[key] = None if est is None or est < 0 else int(est)
        activity[key] = int(act) if act is not None else None
        reads[key] = int(rd) if rd is not None else None
        sizes[key] = (_int(total), _int(idx))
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
        if n is not None and not constraint:
            scans[(_key(nsp, rel, default_schema), ixname)] = int(n)
    rows = conn.execute(
        text(
            "SELECT n.nspname, c.relname, ic.relname, "
            "CASE WHEN ic.relkind = 'I' THEN (SELECT SUM(pg_relation_size(p.relid)) "
            "FROM pg_partition_tree(ic.oid) p) ELSE pg_relation_size(ic.oid) END "
            "FROM pg_index i JOIN pg_class ic ON ic.oid = i.indexrelid "
            "JOIN pg_class c ON c.oid = i.indrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relkind IN ('r', 'p') AND n.nspname = ANY(:nsps)"
        ),
        {"nsps": nsps},
    )
    ix_sizes = {(_key(nsp, rel, default_schema), ixname): _int(size) for nsp, rel, ixname, size in rows}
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
        t.total_bytes, t.index_bytes = sizes.get(t.id, (None, None))
        for ix in t.indexes:
            ix.scans = scans.get((t.id, ix.name))
            ix.size_bytes = ix_sizes.get((t.id, ix.name))


MYSQL_INDEX_STATS_NOTE = (
    "Index sizes were left out: this user can't read mysql.innodb_index_stats. "
    "To include them: GRANT SELECT ON mysql.innodb_index_stats TO <user>;"
)


def _mysql_stats(conn, schema: Schema, default_schema, text) -> None:
    try:
        # MySQL 8 caches information_schema statistics for a day by default; ask for
        # current numbers. MariaDB has no such cache (nor the variable).
        conn.execute(text("SET SESSION information_schema_stats_expiry = 0"))
    except Exception:
        conn.rollback()
    rows = conn.execute(
        text("SELECT TABLE_SCHEMA, TABLE_NAME, TABLE_ROWS, DATA_LENGTH, INDEX_LENGTH "
             "FROM information_schema.TABLES WHERE TABLE_TYPE = 'BASE TABLE'")
    )
    counts, sizes = {}, {}
    for sch, name, est, data, idx in rows:
        key = _key(sch, name, default_schema)
        counts[key] = None if est is None else int(est)
        # INDEX_LENGTH counts secondary indexes only: InnoDB stores rows in the primary key.
        sizes[key] = (None, None) if data is None else (int(data) + int(idx or 0), _int(idx))
    for t in schema.tables:
        t.row_count = counts.get(t.id)
        t.total_bytes, t.index_bytes = sizes.get(t.id, (None, None))
    _mysql_index_sizes(conn, schema, default_schema, text)


def _mysql_index_sizes(conn, schema: Schema, default_schema, text) -> None:
    """Per-index sizes live in InnoDB's persistent statistics, which need a grant
    a read-only application user often lacks: then they stay None and a note says why."""
    import re

    try:
        page = int(conn.execute(text("SELECT @@innodb_page_size")).scalar())
        rows = conn.execute(
            text("SELECT database_name, table_name, index_name, stat_value "
                 "FROM mysql.innodb_index_stats WHERE stat_name = 'size'")
        ).all()
    except Exception as exc:
        conn.rollback()
        if "denied" in str(exc).lower():
            schema.notes.append(MYSQL_INDEX_STATS_NOTE)
        return
    sizes: dict[str, dict[str, int]] = {}  # table id -> index name -> bytes
    for db, tname, ixname, pages in rows:
        # Partitions are listed as "table#p#partition": add them up.
        per_table = sizes.setdefault(_key(db, re.split("#p#", tname, flags=re.IGNORECASE)[0], default_schema), {})
        per_table[ixname] = per_table.get(ixname, 0) + int(pages) * page
    clustered_names = ("PRIMARY", "GEN_CLUST_INDEX")  # InnoDB stores the rows in it
    for t in schema.tables:
        per_table = sizes.get(t.id, {})
        for ix in t.indexes:
            ix.size_bytes = per_table.get(ix.name)
        # information_schema.TABLES only catches up with new indexes after ANALYZE TABLE:
        # take the table's totals from the same statistics so they add up.
        clustered = next((per_table[n] for n in clustered_names if n in per_table), None)
        if clustered is not None:
            t.index_bytes = sum(v for n, v in per_table.items() if n not in clustered_names)
            t.total_bytes = clustered + t.index_bytes


SQLITE_DBSTAT_NOTE = "Sizes on disk were left out: this SQLite build has no dbstat table."


def _sqlite_sizes(conn, schema: Schema, text) -> None:
    """Sizes from the ``dbstat`` virtual table (in most SQLite builds, not all).
    It reads every page of the file, like the ``COUNT(*)`` row counts do."""
    try:
        owners = {name: (kind, tbl) for kind, name, tbl in conn.execute(
            text("SELECT type, name, tbl_name FROM sqlite_master WHERE type IN ('table', 'index')"))}
        pages = dict(conn.execute(text("SELECT name, SUM(pgsize) FROM dbstat GROUP BY name")).all())
    except Exception as exc:
        conn.rollback()
        if "dbstat" in str(exc):
            schema.notes.append(SQLITE_DBSTAT_NOTE)
        return
    totals: dict[str, int] = {}
    indexes: dict[str, int] = {}
    for name, size in pages.items():
        kind, tbl = owners.get(name, (None, None))
        if tbl is None:
            continue
        totals[tbl] = totals.get(tbl, 0) + int(size)
        if kind == "index":
            indexes[tbl] = indexes.get(tbl, 0) + int(size)
    for t in schema.tables:
        if t.schema is not None or t.name not in totals:
            continue  # attached databases are left out
        t.total_bytes = totals[t.name]
        t.index_bytes = indexes.get(t.name, 0)
        for ix in t.indexes:
            ix.size_bytes = _int(pages.get(ix.name)) if ix.name else None


def _int(value) -> int | None:
    return None if value is None else int(value)
