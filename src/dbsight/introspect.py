"""Read a live database's structure into a :class:`~dbsight.model.Schema`.

Introspection goes through SQLAlchemy's inspector, so any database with a
SQLAlchemy dialect works (PostgreSQL, MySQL/MariaDB, SQLite, SQL Server,
Oracle, ...). dbsight only *reads* catalog metadata: it never touches your
data, except for the optional row-count statistics. On PostgreSQL, MySQL/MariaDB
and SQLite the connection is also made read-only (see :func:`_enforce_read_only`),
and introspection stops if that can't be confirmed.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Iterable

from .model import Column, ForeignKey, Index, Schema, Table, View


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


READ_ONLY_DIALECTS = ("postgresql", "mysql", "mariadb", "sqlite")


def _enforce_read_only(engine) -> None:
    """Make every transaction on ``engine`` read-only, whatever the queries do.

    - PostgreSQL: ``SET TRANSACTION READ ONLY`` at the start of every transaction.
      Session settings such as ``default_transaction_read_only`` are not enough:
      poolers in transaction mode (Supavisor, PgBouncer) drop or don't keep them.
    - MySQL/MariaDB: ``SET SESSION TRANSACTION READ ONLY`` once per connection.
      The per-transaction form doesn't stop DDL there (it commits implicitly).
    - SQLite: ``PRAGMA query_only = ON``.

    Other dialects are left alone: they rely on the user's permissions."""
    from sqlalchemy import event

    name = engine.dialect.name
    if name == "postgresql":
        @event.listens_for(engine, "begin")
        def _read_only_transaction(conn):
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
    elif name in ("mysql", "mariadb", "sqlite"):
        statement = "PRAGMA query_only = ON" if name == "sqlite" else "SET SESSION TRANSACTION READ ONLY"

        @event.listens_for(engine, "connect", insert=True)
        def _read_only_session(dbapi_conn, _record):
            cursor = dbapi_conn.cursor()
            try:
                cursor.execute(statement)
            finally:
                cursor.close()


def _is_read_only(conn, text) -> bool | None:
    """Whether the current transaction is read-only (None: not a dialect dbsight enforces)."""
    name = conn.dialect.name
    if name == "postgresql":
        return conn.execute(text("SHOW transaction_read_only")).scalar() == "on"
    if name == "sqlite":
        return conn.execute(text("PRAGMA query_only")).scalar() == 1
    if name in ("mysql", "mariadb"):
        try:
            value = conn.execute(text("SELECT @@transaction_read_only")).scalar()
        except Exception:  # MariaDB before 11.1 only has the old name
            conn.rollback()
            value = conn.execute(text("SELECT @@tx_read_only")).scalar()
        return int(value) == 1
    return None


def _check_read_only(conn, text) -> None:
    try:
        ok = _is_read_only(conn, text)
    except Exception as exc:
        raise IntrospectionError(
            f"Could not make the connection read-only ({exc}). dbsight only reads, and refuses "
            "to go on when it can't guarantee that.") from exc
    if ok is False:
        raise IntrospectionError(
            "The connection is not read-only even after asking for it (a proxy in between?). "
            "dbsight only reads, and refuses to go on when it can't guarantee that.")


def _missing_sqlite_file(url) -> str | None:
    """The path of a SQLite database file that doesn't exist (connecting would create it)."""
    from pathlib import Path

    if url.get_backend_name() != "sqlite":
        return None
    database = url.database
    if not database or database == ":memory:" or database.startswith("file:"):
        return None
    return None if Path(database).exists() else database


def _excluded(name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatch(name, p) for p in patterns)


def introspect(
    url: str,
    schemas: list[str] | None = None,
    exclude: list[str] | None = None,
    stats: bool = True,
    views: bool = True,
) -> Schema:
    """Connect to ``url`` and return the reflected schema.

    :param schemas: database schemas to read (default: the connection's default schema).
    :param exclude: glob patterns of table names to skip, e.g. ``["tmp_*", "django_*"]``.
    :param stats: also collect (estimated, when available) row counts.
    :param views: also read views and materialized views, and what each one reads.
    """
    try:
        from sqlalchemy import create_engine, inspect, text
        from sqlalchemy.engine import make_url
    except ImportError as exc:  # pragma: no cover
        raise IntrospectionError("SQLAlchemy is required: pip install sqlalchemy") from exc

    exclude = exclude or []
    url = _with_installed_driver(url)
    try:
        missing = _missing_sqlite_file(make_url(url))
    except Exception:
        missing = None  # an invalid URL is reported below
    if missing:
        raise IntrospectionError(f"SQLite database file not found: {missing}")
    try:
        engine = create_engine(url)
    except ModuleNotFoundError as exc:
        backend = make_url(url).get_backend_name()
        hint = DRIVER_HINTS.get(backend, f"the Python driver for {backend}")
        raise IntrospectionError(f"Missing database driver ({exc.name}). Install it with: pip install {hint}") from exc
    except Exception as exc:
        raise IntrospectionError(f"Invalid database URL: {exc}") from exc
    _enforce_read_only(engine)

    try:
        with engine.connect() as conn:
            _check_read_only(conn, text)
            insp = inspect(conn)
            default_schema = insp.default_schema_name
            target_schemas = schemas or [default_schema]
            tables: list[Table] = []
            found_views: list[View] = []

            for schema_name in target_schemas:
                # Tables of the default schema get unqualified ids ("users"),
                # others get "schema.table" ids.
                qualifier = None if schema_name in (None, default_schema) else schema_name
                query_schema = None if qualifier is None else schema_name
                names = [n for n in sorted(insp.get_table_names(schema=query_schema)) if not _excluded(n, exclude)]
                if names:
                    tables.extend(_reflect_tables(insp, names, query_schema, qualifier, default_schema))
                if views:
                    found_views.extend(_reflect_views(insp, conn, text, query_schema, qualifier,
                                                      default_schema, exclude))

            database = make_url(url).database
            if engine.dialect.name == "sqlite" and database:
                database = database.replace("\\", "/").rsplit("/", 1)[-1]
            schema = Schema(tables=tables, dialect=engine.dialect.name, database=database,
                            views=found_views, views_included=views)
            if found_views:
                _view_dependencies(conn, schema, default_schema, text)
            if stats:
                _collect_stats(conn, schema, default_schema, text)
            return schema
    except IntrospectionError:
        raise
    except Exception as exc:
        raise IntrospectionError(f"Could not read database: {exc}") from exc
    finally:
        engine.dispose()


def _multi(insp, method: str, names: list[str], schema, default, **kw):
    """Batched reflection (one catalog query for all tables instead of one per
    table, a huge win over the network). Returns {table_name: result}."""
    try:
        res = getattr(insp, method)(schema=schema, filter_names=names, **kw)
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


def _columns(cols: list[dict], pk_cols: list[str] = ()) -> list[Column]:
    return [
        Column(
            name=c["name"],
            type=_type_name(c["type"]),
            nullable=bool(c.get("nullable", True)),
            primary_key=c["name"] in pk_cols,
            default=str(c["default"]) if c.get("default") is not None else None,
            comment=c.get("comment"),
        )
        for c in cols
    ]


def _view_columns(cols: list[dict]) -> list[Column]:
    columns = _columns(cols)
    for c in columns:
        if c.type == "NULL":  # SQLite: a computed column has no declared type
            c.type = ""
    return columns


def _reflect_views(insp, conn, text, query_schema, qualifier, default_schema, exclude) -> list[View]:
    from sqlalchemy.engine.reflection import ObjectKind

    def names(method: str) -> list[str]:
        try:
            # Name the schema: without one, PostgreSQL lists every view on the search_path
            # (Supabase's includes "extensions", whose views would pass for public ones).
            found = getattr(insp, method)(schema=query_schema or default_schema)
        except NotImplementedError:  # only PostgreSQL has materialized views
            return []
        return [n for n in sorted(found) if not _excluded(n, exclude)]

    plain, materialized = names("get_view_names"), names("get_materialized_view_names")
    if not plain and not materialized:
        return []
    every = plain + materialized
    args = (every, query_schema, default_schema)
    kind = ObjectKind.ANY_VIEW
    try:
        all_cols = _multi(insp, "get_multi_columns", *args, kind=kind)
    except Exception:  # one view that no longer compiles fails the whole batch
        conn.rollback()
        all_cols = {}
        for vname in every:
            try:
                all_cols[vname] = insp.get_columns(vname, schema=query_schema)
            except Exception:
                conn.rollback()
    all_comments = _multi(insp, "get_multi_table_comment", *args, kind=kind)
    all_ixs = _multi(insp, "get_multi_indexes", materialized, query_schema, default_schema,
                     kind=ObjectKind.MATERIALIZED_VIEW) if materialized else {}
    definitions = _view_definitions(insp, conn, text, every, query_schema)

    views = []
    for vname in every:
        views.append(
            View(
                name=vname,
                schema=qualifier,
                materialized=vname in materialized,
                columns=_view_columns(all_cols.get(vname) or []),
                definition=definitions.get(vname),
                comment=(all_comments.get(vname) or {}).get("text"),
                indexes=[ix for ix in map(_index_from_reflection, all_ixs.get(vname) or []) if ix],
            )
        )
    return views


def _view_definitions(insp, conn, text, names: list[str], query_schema) -> dict[str, str]:
    if insp.dialect.name in ("mysql", "mariadb"):
        # SHOW CREATE VIEW (what the inspector uses) adds the DEFINER user and options.
        # MySQL qualifies every name with the database: drop the view's own, or the same
        # view in databases with different names (CI vs production) would look different.
        rows = conn.execute(
            text("SELECT TABLE_SCHEMA, TABLE_NAME, VIEW_DEFINITION FROM information_schema.VIEWS "
                 "WHERE TABLE_SCHEMA = COALESCE(:s, DATABASE())"),
            {"s": query_schema},
        )
        return {name: definition.replace(f"`{db}`.", "").strip()
                for db, name, definition in rows if definition}
    if insp.dialect.name == "postgresql":  # one query instead of one per view
        rows = conn.execute(
            text("SELECT c.relname, pg_get_viewdef(c.oid) FROM pg_class c "
                 "JOIN pg_namespace n ON n.oid = c.relnamespace "
                 "WHERE c.relkind IN ('v', 'm') AND n.nspname = COALESCE(:s, current_schema())"),
            {"s": query_schema},
        )
        return {name: definition.strip() for name, definition in rows if definition}
    out = {}
    for name in names:
        try:
            definition = insp.get_view_definition(name, schema=query_schema)
        except Exception:  # e.g. no permission to read it: the view still shows up
            continue
        if definition:
            out[name] = str(definition).strip()
    return out


VIEW_DEPS_NOTE = ("View dependencies were left out: this {} server has no "
                  "information_schema.VIEW_TABLE_USAGE (MySQL 8.0.13 or later has it).")


def _view_dependencies(conn, schema: Schema, default_schema, text) -> None:
    """Fill ``View.depends_on`` from the database's own catalog. Nothing is guessed:
    where the catalog can't tell, the view is left without dependencies."""
    deps: dict[str, set[str]] = {}
    dialect = schema.dialect
    if dialect == "postgresql":
        nsps = sorted({v.schema or default_schema for v in schema.views})
        # A view is a rewrite rule; pg_depend records every relation the rule reads.
        rows = conn.execute(
            text(
                "SELECT DISTINCT vn.nspname, v.relname, dn.nspname, d.relname "
                "FROM pg_rewrite r JOIN pg_class v ON v.oid = r.ev_class "
                "JOIN pg_namespace vn ON vn.oid = v.relnamespace "
                "JOIN pg_depend dep ON dep.objid = r.oid AND dep.classid = 'pg_rewrite'::regclass "
                "AND dep.refclassid = 'pg_class'::regclass "
                "JOIN pg_class d ON d.oid = dep.refobjid JOIN pg_namespace dn ON dn.oid = d.relnamespace "
                "WHERE v.relkind IN ('v', 'm') AND d.oid <> v.oid AND d.relkind IN ('r', 'p', 'v', 'm', 'f') "
                "AND vn.nspname = ANY(:nsps)"
            ),
            {"nsps": nsps},
        )
        for vn, v, dn, d in rows:
            deps.setdefault(_key(vn, v, default_schema), set()).add(_key(dn, d, default_schema))
    elif dialect in ("mysql", "mariadb"):
        try:
            rows = conn.execute(
                text("SELECT VIEW_SCHEMA, VIEW_NAME, TABLE_SCHEMA, TABLE_NAME "
                     "FROM information_schema.VIEW_TABLE_USAGE")
            ).all()
        except Exception:
            conn.rollback()
            schema.notes.append(VIEW_DEPS_NOTE.format(dialect))
            return
        for vs, v, ts, t in rows:
            deps.setdefault(_key(vs, v, default_schema), set()).add(_key(ts, t, default_schema))
    elif dialect == "sqlite":
        deps = _sqlite_view_dependencies(conn, schema, text)
    else:
        schema.notes.append(f"View dependencies aren't read for {dialect} yet: views show up without links.")
        return
    for v in schema.views:
        v.depends_on = sorted(deps.get(v.id, set()) - {v.id})


def _sqlite_view_dependencies(conn, schema: Schema, text) -> dict[str, set[str]]:
    """SQLite keeps no dependency catalog, but its authorizer reports every table read
    while compiling a query. Compiling ``SELECT * FROM view`` would also report what the
    views it reads read (they are expanded inline), so it is compiled in an in-memory
    copy of the schema where every other view is an empty table with the same columns:
    then only what the view reads directly shows up. The database itself is only read.
    Only the main database is covered."""
    import sqlite3

    def q(name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    objects = conn.execute(
        text(
            "SELECT type, name, sql FROM sqlite_master WHERE type IN ('table', 'view') "
            "AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\'")
    ).all()
    view_sql = {name: sql for kind, name, sql in objects if kind == "view" and sql}
    names = {name.lower(): name for _, name, _ in objects}
    shadow = sqlite3.connect(":memory:")
    try:
        for _, name, _ in objects:
            try:
                cols = [r[1] for r in conn.execute(text(f"PRAGMA table_xinfo({q(name)})")).all()]
            except Exception:  # a view that no longer compiles
                cols = []
            shadow.execute(f"CREATE TABLE {q(name)} ({', '.join(q(c) for c in cols or ['_'])})")
        deps: dict[str, set[str]] = {}
        read: set[str] = set()
        collecting = [False]

        def authorizer(action, arg1, arg2, db, source):
            # The copy has only "main"; some SQLite versions (e.g. 3.46) pass None inside a view.
            if collecting[0] and action == sqlite3.SQLITE_READ and arg1 and db in (None, "main"):
                read.add(arg1.lower())
            return sqlite3.SQLITE_OK

        # Installed once: Python 3.10 can't remove an authorizer (set_authorizer(None) came in 3.11).
        shadow.set_authorizer(authorizer)
        for v in schema.views:
            if v.schema is not None or v.name not in view_sql:
                continue
            read.clear()
            shadow.execute(f"DROP TABLE IF EXISTS {q(v.name)}")
            try:
                shadow.execute(view_sql[v.name])
                collecting[0] = True
                shadow.execute(f"EXPLAIN SELECT * FROM {q(v.name)}").fetchall()  # compiles only
            except sqlite3.Error:  # a broken view (e.g. a table it reads was dropped)
                continue
            finally:
                collecting[0] = False
                shadow.execute(f"DROP VIEW IF EXISTS {q(v.name)}")
                cols = [c.name for c in v.columns] or ["_"]
                shadow.execute(f"CREATE TABLE {q(v.name)} ({', '.join(q(c) for c in cols)})")
            deps[v.id] = {names[r] for r in read if r in names and r != v.name.lower()}
        return deps
    finally:
        shadow.close()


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
        columns = _columns(all_cols.get(tname) or [], pk_cols)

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
            t.row_count = t.activity = t.reads = t.last_read = None
            t.total_bytes = t.index_bytes = None
            for ix in t.indexes:
                ix.scans = ix.size_bytes = ix.last_scan = None
        for v in schema.views:
            v.row_count = v.reads = v.total_bytes = v.index_bytes = None
            for ix in v.indexes:
                ix.scans = ix.size_bytes = ix.last_scan = None
    if dialect == "sqlite":
        _sqlite_sizes(conn, schema, text)


def _key(nsp: str, rel: str, default_schema) -> str:
    return rel if nsp == default_schema else f"{nsp}.{rel}"


def _timestamp(value):
    """Store scan timestamps as ISO strings so snapshots stay plain JSON."""
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _postgres_stats(conn, schema: Schema, default_schema, text) -> None:
    # Only the schemas being read: sizing every relation of a big catalog costs time.
    matviews = [v for v in schema.views if v.materialized]
    nsps = sorted({t.schema or default_schema for t in [*schema.tables, *matviews]})
    # last_*_scan columns only exist on PostgreSQL 16+: older servers select NULL.
    has_scan_times = (conn.dialect.server_version_info or (0,)) >= (16,)
    last_read = "MAX(GREATEST(s.last_seq_scan, s.last_idx_scan))" if has_scan_times else "NULL"
    # reltuples is -1 until the table is first analyzed. n_live_tup is only a
    # fallback when positive: it reads 0 after a statistics reset even for
    # populated tables, and "0 rows" would wrongly suggest a dead table.
    # Only leaves store data and record scans. For ordinary relations use their own OID.
    rows = conn.execute(
        text(
            "SELECT n.nspname, c.relname, c.relkind, "
            "COALESCE(NULLIF(c.reltuples, -1)::bigint, NULLIF(SUM(s.n_live_tup), 0)), "
            "SUM(COALESCE(s.seq_scan, 0) + COALESCE(s.idx_scan, 0) + COALESCE(s.n_tup_ins, 0) "
            "+ COALESCE(s.n_tup_upd, 0) + COALESCE(s.n_tup_del, 0)), "
            "SUM(COALESCE(s.seq_scan, 0) + COALESCE(s.idx_scan, 0)), "
            "SUM(pg_total_relation_size(COALESCE(p.relid, c.oid))), "
            "SUM(pg_indexes_size(COALESCE(p.relid, c.oid))), "
            f"{last_read} "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "LEFT JOIN pg_partition_tree(CASE WHEN c.relkind = 'p' THEN c.oid END) p ON p.isleaf "
            "LEFT JOIN pg_stat_user_tables s ON s.relid = COALESCE(p.relid, c.oid) "
            "WHERE c.relkind IN ('r', 'p', 'm') AND n.nspname = ANY(:nsps) "
            "GROUP BY n.nspname, c.relname, c.relkind, c.reltuples"
        ),
        {"nsps": nsps},
    )
    counts, activity, reads, sizes, read_times = {}, {}, {}, {}, {}
    partitioned = set()
    for nsp, rel, kind, est, act, rd, total, idx, when in rows:
        key = _key(nsp, rel, default_schema)
        if kind == "p":
            partitioned.add(key)
        counts[key] = None if est is None or est < 0 else int(est)
        activity[key] = int(act) if act is not None else None
        reads[key] = int(rd) if rd is not None else None
        sizes[key] = (_int(total), _int(idx))
        read_times[key] = _timestamp(when)
    # Attached indexes can't be dropped independently. Count their scans on the
    # parent index, which has no row of its own in pg_stat_user_indexes.
    last_scan = "MAX(s.last_idx_scan)" if has_scan_times else "NULL"
    rows = conn.execute(
        text(
            "SELECT n.nspname, c.relname, ic.relname, SUM(s.idx_scan), "
            "ic.relispartition OR EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conindid = ic.oid "
            f"AND k.contype IN ('p', 'u', 'x')), {last_scan}, "
            "SUM(pg_relation_size(COALESCE(p.relid, ic.oid))) "
            "FROM pg_index i JOIN pg_class ic ON ic.oid = i.indexrelid "
            "JOIN pg_class c ON c.oid = i.indrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
            "LEFT JOIN pg_partition_tree(CASE WHEN ic.relkind = 'I' THEN ic.oid END) p ON p.isleaf "
            "LEFT JOIN pg_stat_user_indexes s ON s.indexrelid = COALESCE(p.relid, ic.oid) "
            "WHERE c.relkind IN ('r', 'p', 'm') AND n.nspname = ANY(:nsps) "
            "GROUP BY n.nspname, c.relname, ic.relname, ic.oid, ic.relispartition"
        ),
        {"nsps": nsps},
    )
    scans, scan_times, ix_sizes = {}, {}, {}
    for nsp, rel, ixname, n, protected, when, size in rows:
        key = (_key(nsp, rel, default_schema), ixname)
        ix_sizes[key] = _int(size)
        if n is not None and not protected:
            scans[key] = int(n)
            scan_times[key] = _timestamp(when)
    age = conn.execute(
        text(
            "SELECT EXTRACT(EPOCH FROM now() - stats_reset) / 86400 "
            "FROM pg_stat_database WHERE datname = current_database()"
        )
    ).scalar()
    schema.stats_days = round(float(age), 1) if age is not None else None
    for t in schema.tables:
        t.partitioned = t.id in partitioned
        t.row_count = counts.get(t.id)
        t.activity = activity.get(t.id)
        t.reads = reads.get(t.id)
        t.last_read = read_times.get(t.id)
        t.total_bytes, t.index_bytes = sizes.get(t.id, (None, None))
        for ix in t.indexes:
            ix.scans = scans.get((t.id, ix.name))
            ix.size_bytes = ix_sizes.get((t.id, ix.name))
            ix.last_scan = scan_times.get((t.id, ix.name))
    for v in matviews:  # pg_stat_user_tables covers materialized views too
        v.row_count = counts.get(v.id)
        v.reads = reads.get(v.id)
        v.total_bytes, v.index_bytes = sizes.get(v.id, (None, None))
        for ix in v.indexes:
            ix.scans = scans.get((v.id, ix.name))
            ix.size_bytes = ix_sizes.get((v.id, ix.name))
            ix.last_scan = scan_times.get((v.id, ix.name))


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
