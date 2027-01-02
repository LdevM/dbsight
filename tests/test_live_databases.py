"""Integration tests against real database servers.

Skipped unless the matching environment variable is set (CI sets them, see
.github/workflows/ci.yml). To run locally:

    docker run -d -p 5432:5432 -e POSTGRES_PASSWORD=dbsight postgres:17
    export DBSIGHT_TEST_POSTGRES_URL=postgresql+psycopg://postgres:dbsight@localhost:5432/postgres
    pytest tests/test_live_databases.py

The target database is wiped of the fixture's tables: never point these
variables at a database you care about.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from dbsight.analysis import Thresholds, analyze
from dbsight.diff import diff
from dbsight.introspect import introspect

FIXTURE = Path(__file__).parent / "fixtures" / "portable.sql"
TABLES = ["invoices", "order_items", "orders", "wishlists", "audit_log", "products", "users"]
VIEWS = ["v_recent_orders", "v_order_users", "v_audit", "v_users"]

TARGETS = {
    "postgresql": os.environ.get("DBSIGHT_TEST_POSTGRES_URL"),
    "mysql": os.environ.get("DBSIGHT_TEST_MYSQL_URL"),
}


def _load_fixture(url: str) -> None:
    from sqlalchemy import create_engine, text

    engine = create_engine(url)
    statements = FIXTURE.read_text().split(";")
    with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            # CASCADE drops the views (and materialized views) that read them, too
            conn.execute(text("DROP TABLE IF EXISTS " + ", ".join(TABLES + ["departments", "employees"]) + " CASCADE"))
        else:
            conn.execute(text("DROP VIEW IF EXISTS " + ", ".join(VIEWS)))
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
            for t in TABLES + ["departments", "employees"]:
                conn.execute(text(f"DROP TABLE IF EXISTS {t}"))
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
        for stmt in statements:
            body = "\n".join(line for line in stmt.splitlines() if not line.strip().startswith("--")).strip()
            if body:
                conn.execute(text(body))
    engine.dispose()


@pytest.mark.parametrize("dialect", list(TARGETS))
def test_live_database(dialect):
    url = TARGETS[dialect]
    if not url:
        pytest.skip(f"set DBSIGHT_TEST_{dialect.upper()}_URL to run")
    _load_fixture(url)

    schema = introspect(url)
    names = {t.id for t in schema.tables}
    assert {"users", "orders", "order_items", "products", "wishlists", "audit_log", "departments", "employees"} <= names

    report = analyze(schema)
    declared = {(e.source, e.target) for e in report.edges if e.kind == "fk"}
    assert {("orders", "users"), ("order_items", "orders"), ("order_items", "products"),
            ("employees", "departments"), ("departments", "employees")} <= declared

    inferred = {(e.source, e.target) for e in report.edges if e.kind == "inferred"}
    assert ("wishlists", "users") in inferred

    rules = {(f.rule, f.table) for f in report.findings}
    assert ("no-primary-key", "audit_log") in rules
    assert ("orphan-table", "audit_log") in rules
    assert ("circular-dependency", "departments") in rules
    products = schema.table("products")
    [ix] = [ix for ix in products.indexes if ix.name == "ix_products_name"]
    if dialect == "postgresql":
        # Usage counters: plain indexes get a scan count, constraint indexes don't.
        assert isinstance(ix.scans, int) and isinstance(products.reads, int)
        uniques = [ix for ix in schema.table("users").indexes if ix.unique]
        assert uniques and all(ix.scans is None for ix in uniques)
    else:
        assert ix.scans is None and products.reads is None

    # Sizes on disk (an empty PostgreSQL table without indexes takes 0 bytes), and each
    # index is part of its table's total. The tests connect as a superuser / root, so
    # MySQL's per-index statistics are readable.
    assert all(t.total_bytes is not None for t in schema.tables)
    assert 0 < ix.size_bytes <= products.index_bytes <= products.total_bytes
    assert schema.notes == []

    # INTEGER/BIGINT mismatch does not exist in the fixture; types must line up.
    assert not [f for f in report.findings if f.rule == "fk-type-mismatch"]


# A migration on top of the fixture; dialect-specific where the syntax differs.
MIGRATION = [
    "ALTER TABLE users ADD COLUMN phone VARCHAR(20)",
    "ALTER TABLE wishlists ADD CONSTRAINT fk_wishlists_user FOREIGN KEY (user_id) REFERENCES users (id)",
    "CREATE TABLE invoices (id INTEGER NOT NULL, order_id BIGINT NOT NULL, PRIMARY KEY (id), "
    "CONSTRAINT fk_invoices_order FOREIGN KEY (order_id) REFERENCES orders (id))",
]
MIGRATION_BY_DIALECT = {
    "postgresql": ["ALTER INDEX ix_products_name RENAME TO ix_products_title",
                   "ALTER TABLE products ALTER COLUMN name DROP NOT NULL"],
    "mysql": ["ALTER TABLE products RENAME INDEX ix_products_name TO ix_products_title",
              "ALTER TABLE products MODIFY name VARCHAR(200) NULL"],
}


@pytest.mark.parametrize("dialect", list(TARGETS))
def test_live_diff(dialect):
    url = TARGETS[dialect]
    if not url:
        pytest.skip(f"set DBSIGHT_TEST_{dialect.upper()}_URL to run")
    from sqlalchemy import create_engine, text

    _load_fixture(url)
    before = introspect(url)
    engine = create_engine(url)
    with engine.begin() as conn:
        for stmt in MIGRATION + MIGRATION_BY_DIALECT[dialect]:
            conn.execute(text(stmt))
    engine.dispose()
    after = introspect(url)

    d = diff(before, after)
    got = {(c.kind, c.object, c.table, c.name) for c in d.changes}
    assert {
        ("added", "table", "invoices", None),
        ("added", "column", "users", "phone"),
        ("added", "foreign key", "wishlists", "fk_wishlists_user"),
        ("changed", "index", "products", "ix_products_title"),
        ("changed", "column", "products", "name"),
    } <= got
    assert not [c for c in d.changes if c.table not in ("invoices", "users", "wishlists", "products")]
    [rename] = [c for c in d.changes if c.object == "index" and c.kind == "changed"]
    assert rename.detail == "renamed ix_products_name → ix_products_title"

    new = {(f.rule, f.table) for f in d.new_findings}
    resolved = {(f.rule, f.table) for f in d.resolved_findings}
    assert ("inferred-relation", "wishlists") in resolved
    if dialect == "postgresql":
        assert {("fk-without-index", "invoices"), ("fk-without-index", "wishlists")} <= new
    else:  # MySQL indexes every foreign key by itself
        assert ("added", "index", "wishlists", "fk_wishlists_user") in got
        assert not [f for f in d.new_findings if f.rule == "fk-without-index"]


# Views on top of the fixture. v_audit reads audit_log, which has no foreign keys:
# it must stop being an orphan. v_recent_orders reads another view.
VIEW_DDL = [
    "CREATE VIEW v_order_users AS SELECT o.id, o.user_id, u.email FROM orders o JOIN users u ON u.id = o.user_id",
    "CREATE VIEW v_recent_orders AS SELECT id, email FROM v_order_users WHERE id > 10",
    "CREATE VIEW v_audit AS SELECT action, COUNT(*) AS n FROM audit_log GROUP BY action",
]
VIEW_DDL_BY_DIALECT = {
    "postgresql": [
        "CREATE MATERIALIZED VIEW mv_products AS SELECT p.id, p.name FROM products p",
        "CREATE UNIQUE INDEX ix_mv_products_id ON mv_products (id)",
        "COMMENT ON VIEW v_audit IS 'actions per type'",
        "CREATE SCHEMA IF NOT EXISTS reporting",
        "CREATE VIEW reporting.v_emails AS SELECT email FROM users",
        "ANALYZE mv_products",
    ],
    "mysql": [],
}


def _run(url: str, statements: list[str]) -> None:
    from sqlalchemy import create_engine, text

    engine = create_engine(url)
    with engine.begin() as conn:
        for stmt in statements:
            conn.execute(text(stmt))
    engine.dispose()


@pytest.mark.parametrize("dialect", list(TARGETS))
def test_live_last_used_timestamps(dialect):
    url = TARGETS[dialect]
    if not url:
        pytest.skip(f"set DBSIGHT_TEST_{dialect.upper()}_URL to run")
    _load_fixture(url)
    if dialect == "postgresql":
        # Force one index scan and one sequential scan, then flush the counters.
        _run(url, [
            "SET enable_seqscan = off",
            "SELECT name FROM products WHERE name = 'nonexistent'",
            "RESET enable_seqscan",
            "SELECT COUNT(*) FROM products",
            "SELECT pg_stat_force_next_flush()",
        ])

    schema = introspect(url)
    products = schema.table("products")
    [ix] = [ix for ix in products.indexes if ix.name == "ix_products_name"]
    if dialect == "postgresql":  # last_*_scan columns exist from PostgreSQL 16 on
        assert isinstance(ix.last_scan, str) and isinstance(products.last_read, str)
        scanned = datetime.fromisoformat(ix.last_scan)
        read = datetime.fromisoformat(products.last_read)
        assert scanned <= read <= datetime.now(timezone.utc)
        assert (datetime.now(timezone.utc) - read).total_seconds() < 3600
    else:
        assert ix.last_scan is None and products.last_read is None
    assert schema.notes == []


def test_postgres_partition_usage():
    url = TARGETS["postgresql"]
    if not url:
        pytest.skip("set DBSIGHT_TEST_POSTGRES_URL to run")
    _run(url, [
        "CREATE TABLE events (id int, kind text) PARTITION BY RANGE (id)",
        "CREATE TABLE events_a PARTITION OF events FOR VALUES FROM (0) TO (100)",
        "CREATE TABLE events_b PARTITION OF events FOR VALUES FROM (100) TO (200)",
        "INSERT INTO events SELECT i, 'a' FROM generate_series(0, 199) i",
        "ANALYZE events",
        "SELECT count(*) FROM events",
        "CREATE INDEX ix_events_kind ON events (kind)",
        "CREATE INDEX ix_local ON events_a (id)",
        "SELECT pg_stat_force_next_flush()",
    ])
    try:
        schema = introspect(url)
        events = schema.table("events")
        parts = [schema.table("events_a"), schema.table("events_b")]
        assert events.reads == sum(t.reads for t in parts) > 0
        assert events.activity == sum(t.activity for t in parts)
        assert events.last_read == max((t.last_read for t in parts if t.last_read), default=None)
        report = analyze(schema, thresholds=Thresholds(min_stats_days=0))
        assert not [f for f in report.findings if f.rule == "unread-table" and f.table == "events"]
        unused = {f.subject: f.suggestion for f in report.findings
                  if f.rule == "unused-index" and f.table in ("events", "events_a", "events_b")}
        assert set(unused) == {"events.ix_events_kind", "events_a.ix_local"}
        drop = unused["events.ix_events_kind"]  # no concurrent drop on a partitioned index
        assert drop.endswith('DROP INDEX "ix_events_kind";')
        assert 'DROP INDEX CONCURRENTLY "ix_local"' in unused["events_a.ix_local"]

        _run(url, [
            "SET enable_seqscan = off",
            "SELECT id FROM events WHERE kind = 'missing'",
            "SELECT pg_stat_force_next_flush()",
        ])
        [ix] = introspect(url).table("events").indexes
        assert ix.scans == 2
        if events.last_read:  # PostgreSQL 16+
            assert ix.last_scan is not None
        _run(url, [drop])  # valid SQL, and it takes the partitions' indexes with it
        after = introspect(url)
        assert not after.table("events").indexes and not after.table("events_b").indexes
    finally:
        _run(url, ["DROP TABLE events"])


@pytest.mark.parametrize("dialect", list(TARGETS))
def test_live_views(dialect):
    url = TARGETS[dialect]
    if not url:
        pytest.skip(f"set DBSIGHT_TEST_{dialect.upper()}_URL to run")
    _load_fixture(url)
    _run(url, VIEW_DDL + VIEW_DDL_BY_DIALECT[dialect])

    schema = introspect(url)
    assert schema.views_included and schema.notes == []
    views = {v.id: v for v in schema.views}
    deps = {vid: v.depends_on for vid, v in views.items()}
    expected = {"v_order_users": ["orders", "users"], "v_recent_orders": ["v_order_users"],
                "v_audit": ["audit_log"]}
    if dialect == "postgresql":
        expected["mv_products"] = ["products"]
    assert deps == expected
    assert [c.name for c in views["v_order_users"].columns] == ["id", "user_id", "email"]
    assert all(v.definition and "select" in v.definition.lower() for v in views.values())
    # MySQL qualifies names with the database; dbsight drops it so diffs work across databases
    assert not any(f"`{schema.database}`." in v.definition for v in views.values())
    # views are not tables: no table rule may report them
    report = analyze(schema)
    assert not [f for f in report.findings if f.table in views]
    # audit_log is read by a view: not an orphan any more (it still has no primary key)
    rules = {(f.rule, f.table) for f in report.findings}
    assert ("orphan-table", "audit_log") not in rules and ("no-primary-key", "audit_log") in rules
    assert "audit_log" not in report.orphans

    if dialect == "postgresql":
        mv = views["mv_products"]
        assert mv.materialized and not views["v_audit"].materialized
        assert views["v_audit"].comment == "actions per type"
        [ix] = mv.indexes
        assert ix.name == "ix_mv_products_id" and ix.unique and isinstance(ix.scans, int)
        assert mv.row_count == 0 and isinstance(mv.reads, int)
        assert 0 < ix.size_bytes <= mv.index_bytes <= mv.total_bytes
        # a view in another schema: linked when both schemas are read, external otherwise
        both = introspect(url, schemas=["public", "reporting"])
        assert both.view("reporting.v_emails").depends_on == ["users"]
        assert ("reporting.v_emails", "users") in {(e.source, e.target) for e in analyze(both).edges}
        alone = introspect(url, schemas=["reporting"])
        assert [v.id for v in alone.views] == ["reporting.v_emails"]
        assert not [e for e in analyze(alone).edges if e.kind == "view"]
        # views of other schemas on the search_path (Supabase puts "extensions" there) stay out
        on_path = introspect(url + ("&" if "?" in url else "?") + "options=-csearch_path%3Dpublic,reporting")
        assert "v_emails" not in {v.name for v in on_path.views}
    else:
        assert not any(v.materialized for v in views.values())

    # --no-views
    assert introspect(url, views=False).views == []

    # diff: one view changed, one dropped, one added
    before = schema
    _run(url, [
        "DROP VIEW v_audit",
        "CREATE VIEW v_users AS SELECT id FROM users",
        "CREATE OR REPLACE VIEW v_recent_orders AS SELECT id, email FROM v_order_users WHERE id > 20",
    ])
    d = diff(before, introspect(url))
    got = {(c.kind, c.object, c.table, c.detail) for c in d.changes}
    assert got == {
        ("removed", "view", "v_audit", "2 columns, reads audit_log"),
        ("added", "view", "v_users", "1 column, reads users"),
        ("changed", "view", "v_recent_orders", "definition changed"),
    }
    # with v_audit gone, audit_log is an orphan again
    assert ("orphan-table", "audit_log") in {(f.rule, f.table) for f in d.new_findings}


@pytest.mark.parametrize("dialect", list(TARGETS))
def test_live_config(dialect, tmp_path, capsys):
    url = TARGETS[dialect]
    if not url:
        pytest.skip(f"set DBSIGHT_TEST_{dialect.upper()}_URL to run")
    _load_fixture(url)
    import json

    from dbsight.cli import main

    cfg = tmp_path / "dbsight.toml"
    cfg.write_text("""
exclude = ["wishlists"]
fail-on = "high"
[thresholds]
hub-min-degree = 1
[[ignore]]
rule = "no-primary-key"
tables = ["audit_log"]
reason = "append-only"
""")
    code = main(["report", url, "--config", str(cfg), "-f", "json"])
    report = json.loads(capsys.readouterr().out)
    assert code == (1 if any(f["severity"] == "high" for f in report["findings"]) else 0)  # fail-on from the file
    assert "wishlists" not in {t["name"] for t in report["schema"]["tables"]}
    [ignored] = report["ignored"]
    assert (ignored["rule"], ignored["table"], ignored["reason"]) == ("no-primary-key", "audit_log", "append-only")
    assert any(f["rule"] == "hub-table" for f in report["findings"])
    assert main(["report", url, "--config", str(cfg), "--no-config", "--fail-on", "high"]) == 1


@pytest.mark.parametrize("dialect", list(TARGETS))
def test_live_report_layout(dialect, tmp_path, capsys):
    """Folding, grouping and filters on a real database: every finding still shows up."""
    url = TARGETS[dialect]
    if not url:
        pytest.skip(f"set DBSIGHT_TEST_{dialect.upper()}_URL to run")
    _load_fixture(url)
    import json

    from dbsight.cli import main

    main(["report", url, "--no-config", "-f", "json"])
    data = json.loads(capsys.readouterr().out)
    findings = data["findings"]
    assert findings and set(data["rules"]) == {f["rule"] for f in findings}
    for args in ([], ["--group-by", "rule", "-v"], ["--group-by", "table"], ["-f", "markdown"]):
        main(["report", url, "--no-config", *args])
        out = capsys.readouterr().out
        for f in findings:
            label = f["subject"] or f["table"]
            fix = f["suggestion"].splitlines()[-1] if f["suggestion"] else "\0"  # -v: the script is the list
            assert label in out or f["title"] in out or f["title"].replace("`", "") in out or fix in out, (args, f)
    main(["report", url, "--no-config", "--min-severity", "high", "--top", "0"])
    out = capsys.readouterr().out
    lower = [f for f in findings if f["severity"] != "high"]
    assert ("Hidden:" in out) == bool(lower)


@pytest.mark.parametrize("dialect", list(TARGETS))
def test_live_context(dialect, tmp_path, capsys):
    """dbsight context on a real database: every table and finding, ids equal to the
    JSON report's and to a snapshot's, never the URL."""
    url = TARGETS[dialect]
    if not url:
        pytest.skip(f"set DBSIGHT_TEST_{dialect.upper()}_URL to run")
    _load_fixture(url)
    import json

    from dbsight.cli import main

    main(["report", url, "--no-config", "-f", "json"])
    data = json.loads(capsys.readouterr().out)
    main(["context", url, "--no-config"])
    out = capsys.readouterr().out
    assert url.split("://", 1)[1].split("@")[0] not in out  # no user:password
    for t in data["schema"]["tables"]:
        assert f"- {t['name']}" in out, t["name"]
    for f in data["findings"]:
        assert f["id"] in out, f
    assert "## Caveats" in out
    snap = tmp_path / "schema.json"
    main(["export", url, "--no-config", "-f", "schema", "-o", str(snap)])
    capsys.readouterr()
    main(["context", str(snap), "--no-config"])
    from_snapshot = capsys.readouterr().out
    assert sorted(re.findall(r"F-\w+", from_snapshot)) == sorted(re.findall(r"F-\w+", out))
    main(["context", url, "--no-config", "--focus", "orders", "--depth", "1"])
    focused = capsys.readouterr().out
    assert "- users" in focused and "- order_items" in focused and "- audit_log" not in focused


@pytest.mark.parametrize("dialect", list(TARGETS))
def test_live_baseline(dialect, tmp_path, capsys):
    """A baseline from a real database: same bytes from the live database and from a
    snapshot, 0 new findings with it, a migration's new problem fails, a fixed one is stale."""
    url = TARGETS[dialect]
    if not url:
        pytest.skip(f"set DBSIGHT_TEST_{dialect.upper()}_URL to run")
    _load_fixture(url)
    import json

    from dbsight.cli import main

    live, again, snap_base = tmp_path / "live.json", tmp_path / "again.json", tmp_path / "snap.json"
    snap = tmp_path / "schema.json"
    assert main(["baseline", url, "--no-config", "-o", str(live)]) == 0
    assert main(["baseline", url, "--no-config", "-o", str(again)]) == 0
    main(["export", url, "--no-config", "-f", "schema", "-o", str(snap)])
    assert main(["baseline", str(snap), "--no-config", "-o", str(snap_base)]) == 0
    assert live.read_bytes() == again.read_bytes() == snap_base.read_bytes()
    assert url.split("://", 1)[1].split("@")[0] not in live.read_text()  # no user:password
    capsys.readouterr()

    assert main(["report", url, "--no-config", "--baseline", str(live), "--fail-on", "low", "-f", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["findings"] == [] and data["stale"] == []
    assert len(data["accepted"]) == len(json.loads(live.read_text())["entries"])

    # a migration adds a table without a primary key, and fixes audit_log's missing one
    pk_fix = {"postgresql": "ALTER TABLE audit_log ADD COLUMN id SERIAL PRIMARY KEY",
              "mysql": "ALTER TABLE audit_log ADD COLUMN id INT AUTO_INCREMENT PRIMARY KEY"}[dialect]
    _run(url, ["CREATE TABLE scratch (note VARCHAR(20))", pk_fix])
    try:
        assert main(["report", url, "--no-config", "--baseline", str(live), "--fail-on", "high", "-f", "json"]) == 1
        data = json.loads(capsys.readouterr().out)
        assert ("no-primary-key", "scratch") in {(f["rule"], f["table"]) for f in data["findings"]}
        stale = {(e["rule"], e["table"]) for e in data["stale"] if e["checked"]}
        assert ("no-primary-key", "audit_log") in stale
        assert main(["baseline", url, "--no-config", "-o", str(live), "--prune"]) == 0
        entries = {(e["rule"], e["table"]) for e in json.loads(live.read_text())["entries"]}
        assert ("no-primary-key", "scratch") in entries and ("no-primary-key", "audit_log") not in entries
    finally:
        _run(url, ["DROP TABLE scratch"])


@pytest.mark.parametrize("dialect", list(TARGETS))
def test_live_read_only(dialect):
    """Every transaction dbsight opens is read-only, also the ones it reopens after a
    rollback, and DDL is refused too (on MySQL only the session setting stops it)."""
    from sqlalchemy import create_engine, text

    from dbsight.introspect import _check_read_only, _enforce_read_only

    url = TARGETS[dialect]
    if not url:
        pytest.skip(f"set DBSIGHT_TEST_{dialect.upper()}_URL to run")
    _load_fixture(url)
    _run(url, ["DROP TABLE IF EXISTS ro_probe"])
    engine = create_engine(url)
    _enforce_read_only(engine)
    with engine.connect() as conn:
        _check_read_only(conn, text)
        for stmt in ("CREATE TABLE ro_probe (id INT)", "DROP TABLE audit_log",
                     "INSERT INTO users (id, email) VALUES (999, 'x@example.com')",
                     "UPDATE products SET name = 'x'"):
            with pytest.raises(Exception, match=r"(?i)read[- ]only"):
                conn.execute(text(stmt))
            conn.rollback()
            _check_read_only(conn, text)
    engine.dispose()
    schema = introspect(url)
    assert schema.table("ro_probe") is None and schema.table("audit_log") is not None


def test_live_partial_index_on_fk():
    """A soft-delete index on the FK columns, never used: one finding, not two (#25)."""
    url = TARGETS["postgresql"]
    if not url:
        pytest.skip("set DBSIGHT_TEST_POSTGRES_URL to run")
    from sqlalchemy import create_engine, text

    engine = create_engine(url)
    drop = "DROP TABLE IF EXISTS partial_notes, partial_parents"
    with engine.begin() as conn:
        conn.execute(text(drop))
        conn.execute(text("CREATE TABLE partial_parents (id bigint PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE partial_notes (id bigint PRIMARY KEY, parent_id bigint REFERENCES "
                          "partial_parents (id), created_at timestamptz, deleted_at timestamptz)"))
        conn.execute(text("CREATE INDEX partial_notes_idx ON partial_notes (parent_id, created_at) "
                          "WHERE parent_id IS NOT NULL AND deleted_at IS NULL"))
        conn.execute(text("INSERT INTO partial_notes (id) SELECT generate_series(1, 2000)"))
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("ANALYZE partial_notes"))
    try:
        schema = introspect(url)
        schema.stats_days = 30  # a fresh server: pretend the counters are old enough
        # the counters reach pg_stat_* with a delay
        t = schema.table("partial_notes")
        [ix] = t.indexes
        assert ix.scans == 0 and "deleted_at IS NULL" in ix.where
        t.reads = t.reads or 1
        [f] = [f for f in analyze(schema).findings
               if f.table == "partial_notes" and f.rule in ("fk-without-index", "unused-index")]
        assert f.rule == "fk-without-index" and "partial_notes_idx" in f.suggestion
        with engine.begin() as conn:  # the whole suggestion, DROP included, is valid SQL
            for stmt in f.suggestion.replace("-- DROP INDEX CONCURRENTLY", "DROP INDEX").split(";"):
                if stmt.strip():
                    conn.execute(text(stmt))
        after = introspect(url)
        assert [ix.name for ix in after.table("partial_notes").indexes] == ["ix_partial_notes_parent_id"]
        assert not [f for f in analyze(after).findings if f.table == "partial_notes" and f.rule == "fk-without-index"]
    finally:
        with engine.begin() as conn:
            conn.execute(text(drop))
        engine.dispose()
