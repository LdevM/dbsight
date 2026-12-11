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
from pathlib import Path

import pytest

from dbsight.analysis import analyze
from dbsight.introspect import introspect

FIXTURE = Path(__file__).parent / "fixtures" / "portable.sql"
TABLES = ["order_items", "orders", "wishlists", "audit_log", "products", "users"]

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
            conn.execute(text("DROP TABLE IF EXISTS " + ", ".join(TABLES + ["departments", "employees"]) + " CASCADE"))
        else:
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
