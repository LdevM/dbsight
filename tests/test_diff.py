import json
import sqlite3

import pytest

from dbsight.analysis import Finding
from dbsight.cli import main
from dbsight.demo import build_demo_db
from dbsight.diff import diff, diff_findings, diff_schemas, exclude_tables, strip_stats
from dbsight.model import Column, ForeignKey, Index, Schema, Table
from dbsight.render import to_diff_markdown, to_diff_text


def tbl(name, cols=("id",), pk=("id",), fks=(), indexes=(), rows=None, types=None):
    types = types or {}
    return Table(
        name=name,
        columns=[Column(c, types.get(c, "INTEGER"), primary_key=c in pk) for c in cols],
        primary_key=list(pk),
        foreign_keys=list(fks),
        indexes=list(indexes),
        row_count=rows,
    )


def fk(col, ref, name=None, **kw):
    return ForeignKey(name, [col], ref, ["id"], **kw)


def changes(old_tables, new_tables):
    return [(c.kind, c.object, c.table, c.name, c.detail)
            for c in diff_schemas(Schema(old_tables), Schema(new_tables))]


# ------------------------------------------------------------------ schema changes


def test_identical_schemas_have_no_changes():
    t = [tbl("users", ("id", "email")), tbl("orders", ("id", "user_id"), fks=[fk("user_id", "users")])]
    assert changes(t, t) == []


def test_tables_added_and_removed():
    old = [tbl("users"), tbl("legacy")]
    new = [tbl("users"), tbl("invoices", ("id", "order_id"), fks=[fk("order_id", "users")])]
    assert changes(old, new) == [
        ("added", "table", "invoices", None, "2 columns, 1 foreign key"),
        ("removed", "table", "legacy", None, "1 column"),
    ]


def test_renamed_table_is_removed_plus_added():
    assert [c[:3] for c in changes([tbl("clients")], [tbl("customers")])] == [
        ("removed", "table", "clients"), ("added", "table", "customers")]


def test_column_changes():
    old = tbl("users", ("id", "email", "age", "nick"))
    new = tbl("users", ("id", "email", "age", "status"), types={"age": "BIGINT"})
    new.column("email").nullable = False
    new.column("status").default = "'active'"
    assert changes([old], [new]) == [
        ("removed", "column", "users", "nick", "INTEGER"),
        ("changed", "column", "users", "email", "NULL → NOT NULL"),
        ("changed", "column", "users", "age", "type INTEGER → BIGINT"),
        ("added", "column", "users", "status", "INTEGER DEFAULT 'active'"),
    ]


def test_column_type_case_and_spacing_are_not_changes():
    old = tbl("t", ("id", "v"), types={"v": "NUMERIC(10, 2)"})
    new = tbl("t", ("id", "v"), types={"v": "numeric(10,  2)"})
    assert changes([old], [new]) == []


def test_renamed_column_is_removed_plus_added():
    out = changes([tbl("users", ("id", "mail"))], [tbl("users", ("id", "email"))])
    assert [(c[0], c[3]) for c in out] == [("removed", "mail"), ("added", "email")]


def test_primary_key_changes():
    assert changes([tbl("t", pk=())], [tbl("t")]) == [("added", "primary key", "t", None, "(id)")]
    assert changes([tbl("t")], [tbl("t", pk=())]) == [("removed", "primary key", "t", None, "(id)")]
    old, new = tbl("t", ("a", "b"), pk=("a",)), tbl("t", ("a", "b"), pk=("a", "b"))
    assert changes([old], [new]) == [("changed", "primary key", "t", None, "(a) → (a, b)")]


def test_foreign_key_matched_by_structure_not_name():
    old = tbl("orders", ("id", "user_id"), fks=[fk("user_id", "users", "orders_user_id_fkey")])
    new = tbl("orders", ("id", "user_id"), fks=[fk("user_id", "users", "fk_orders_user")])
    assert changes([old], [new]) == [
        ("changed", "foreign key", "orders", "fk_orders_user", "renamed orders_user_id_fkey → fk_orders_user")]


def test_foreign_key_actions():
    old = tbl("orders", ("id", "user_id"), fks=[fk("user_id", "users", "f")])
    new = tbl("orders", ("id", "user_id"), fks=[fk("user_id", "users", "f", on_delete="cascade")])
    assert changes([old], [new]) == [("changed", "foreign key", "orders", "f", "ON DELETE NO ACTION → CASCADE")]
    # an explicit NO ACTION is the default, not a change
    same = tbl("orders", ("id", "user_id"), fks=[fk("user_id", "users", "f", on_update="NO ACTION")])
    assert changes([old], [same]) == []


def test_foreign_key_added_and_removed():
    old = tbl("orders", ("id", "user_id", "shop_id"), fks=[fk("shop_id", "shops")])
    new = tbl("orders", ("id", "user_id", "shop_id"), fks=[fk("user_id", "users")])
    assert changes([old], [new]) == [
        ("removed", "foreign key", "orders", None, "(shop_id) → shops(id)"),
        ("added", "foreign key", "orders", None, "(user_id) → users(id)"),
    ]


def test_foreign_key_retargeted_under_the_same_name():
    old = tbl("orders", ("id", "user_id"), fks=[fk("user_id", "users", "f")])
    new = tbl("orders", ("id", "user_id"), fks=[fk("user_id", "accounts", "f")])
    assert changes([old], [new]) == [
        ("changed", "foreign key", "orders", "f", "(user_id) → users(id) → (user_id) → accounts(id)")]


def test_index_changes():
    old = tbl("t", ("id", "a", "b"), indexes=[
        Index("ix_a", ["a"]), Index("ix_b", ["b"]), Index("ix_gone", ["a", "b"]),
        Index("ix_p", ["a"], where="(b IS NULL)")])
    new = tbl("t", ("id", "a", "b"), indexes=[
        Index("ix_a_renamed", ["a"], method="btree"),  # same index, new name; btree is the default
        Index("ix_b", ["b"], unique=True),  # same name, now unique
        Index("ix_new", ["b"], method="gin"),
        Index("ix_p", ["a"], where="(b  IS NULL)")])  # only whitespace differs
    assert changes([old], [new]) == [
        ("removed", "index", "t", "ix_gone", "(a, b)"),
        ("added", "index", "t", "ix_new", "(b) USING gin"),
        ("changed", "index", "t", "ix_a_renamed", "renamed ix_a → ix_a_renamed"),
        ("changed", "index", "t", "ix_b", "(b) → UNIQUE (b)"),
    ]


def test_statistics_are_not_schema_changes():
    old = tbl("t", rows=10, indexes=[Index("ix", ["id"], scans=0, size_bytes=8192)])
    new = tbl("t", rows=99999, indexes=[Index("ix", ["id"], scans=5000, size_bytes=1 << 30)])
    assert changes([old], [new]) == []


def test_strip_stats_does_not_touch_the_original():
    s = Schema([tbl("t", rows=5)], stats_days=30)
    stripped = strip_stats(s)
    assert stripped.tables[0].row_count is None and stripped.stats_days is None
    assert s.tables[0].row_count == 5 and s.stats_days == 30


def test_exclude_tables():
    s = Schema([tbl("users"), tbl("django_session"), tbl("django_migrations")])
    assert [t.name for t in exclude_tables(s, ["django_*"]).tables] == ["users"]
    assert exclude_tables(s, []) is s


# ------------------------------------------------------------------ findings


def F(rule, title, severity="low", table="t"):  # noqa: N802
    return Finding(rule, severity, table, title, "")


def test_findings_new_and_resolved():
    old = [F("a", "`t` one"), F("b", "`t` two")]
    new = [F("b", "`t` two"), F("c", "`t` three")]
    added, resolved = diff_findings(old, new)
    assert [f.rule for f in added] == ["c"] and [f.rule for f in resolved] == ["a"]


def test_numbers_outside_backticks_do_not_make_a_finding_new():
    old = [F("hub-table", "`users` is a hub with 8 relationships")]
    new = [F("hub-table", "`users` is a hub with 12 relationships")]
    assert diff_findings(old, new) == ([], [])


def test_numbers_inside_backticks_still_tell_findings_apart():
    old = [F("orphan-table", "`log_2023` is isolated", table="log_2023")]
    new = [F("orphan-table", "`log_2024` is isolated", table="log_2024")]
    added, resolved = diff_findings(old, new)
    assert len(added) == 1 and len(resolved) == 1


def test_severity_change_counts_as_new():
    added, resolved = diff_findings([F("x", "`t` y", "low")], [F("x", "`t` y", "high")])
    assert [f.severity for f in added] == ["high"] and [f.severity for f in resolved] == ["low"]


def test_duplicate_findings_are_counted():
    added, _ = diff_findings([F("x", "`t` y")], [F("x", "`t` y"), F("x", "`t` y")])
    assert len(added) == 1


def test_diff_reports_fk_without_index_introduced_by_a_migration():
    old = Schema([tbl("users")])
    new = Schema([tbl("users"), tbl("orders", ("id", "user_id"), fks=[fk("user_id", "users")])])
    d = diff(old, new)
    assert [(f.rule, f.table) for f in d.new_findings] == [("fk-without-index", "orders")]
    assert d.new_findings[0].severity == "medium"
    assert [(f.rule, f.table) for f in d.resolved_findings] == [("orphan-table", "users")]  # now referenced


def test_diff_ignores_usage_rules_unless_asked():
    def schema(scans):
        t = tbl("users", ("id", "email"), rows=5000, indexes=[Index("ix_email", ["email"], scans=scans)])
        t.reads, t.activity = 900, 1000
        o = tbl("orders", ("id", "user_id"), fks=[fk("user_id", "users")], rows=5000,
                indexes=[Index("ix_user", ["user_id"])])
        return Schema([t, o], dialect="postgresql", stats_days=30)

    assert diff(schema(50), schema(0)).new_findings == []
    assert [f.rule for f in diff(schema(50), schema(0), with_stats=True).new_findings] == ["unused-index"]


def test_fresh_database_row_counts_do_not_change_severities():
    # A CI database after migrations is empty: without stats, an isolated table is
    # "isolated" on both sides instead of turning into "isolated and empty" (high).
    old = Schema([tbl("users", rows=1200), tbl("audit", pk=(), rows=900)])
    new = Schema([tbl("users", rows=0), tbl("audit", pk=(), rows=0)])
    d = diff(old, new)
    assert d.new_findings == [] and d.resolved_findings == []


def test_diff_honours_ignore():
    new = Schema([tbl("users"), tbl("orders", ("id", "user_id"), fks=[fk("user_id", "users")])])
    assert diff(Schema([tbl("users")]), new, ignore=["fk-without-index"]).new_findings == []


def test_cross_dialect_note():
    d = diff(Schema([tbl("t")], dialect="sqlite"), Schema([tbl("t")], dialect="postgresql"))
    assert d.notes and "sqlite with postgresql" in d.notes[0]


def test_renderers_without_changes():
    d = diff(Schema([tbl("t")]), Schema([tbl("t")]))
    assert "No schema changes." in to_diff_text(d)
    assert "No new or resolved findings." in to_diff_text(d)
    md = to_diff_markdown(d)
    assert "No schema changes." in md and "### New findings (0)" in md


def test_markdown_summary_escapes_titles():
    new = Schema([tbl("users"), tbl("<b>x", ("id", "user_id"), fks=[fk("user_id", "users")])])
    md = to_diff_markdown(diff(Schema([tbl("users")]), new))
    assert "<summary>🟠 Foreign key <code>&lt;b&gt;x(user_id)</code> has no index" in md


# ------------------------------------------------------------------ CLI on the demo

MIGRATION = """
CREATE TABLE invoices (
    id INTEGER PRIMARY KEY,
    order_id BIGINT NOT NULL REFERENCES orders(id),
    total NUMERIC(10, 2) NOT NULL DEFAULT 0
);
ALTER TABLE users ADD COLUMN phone VARCHAR(20);
DROP TABLE legacy_newsletter_2019;
DROP INDEX ix_orders_user;
DROP INDEX ix_reviews_user_id;
CREATE INDEX ix_reviews_by_user ON reviews (user_id);
CREATE INDEX ix_orders_created ON orders (created_at);
"""


@pytest.fixture(scope="module")
def migrated(tmp_path_factory):
    d = tmp_path_factory.mktemp("diff")
    old = build_demo_db(d / "before.db")
    new = build_demo_db(d / "after.db")
    conn = sqlite3.connect(new)
    conn.executescript(MIGRATION)
    conn.close()
    snapshot = d / "before.json"
    main(["export", str(old), "-f", "schema", "-o", str(snapshot)])
    return snapshot, old, new


def test_demo_migration_json(migrated, capsys):
    snapshot, _, new = migrated
    capsys.readouterr()
    assert main(["diff", str(snapshot), str(new), "-f", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["format"] == "dbsight-diff"
    assert data["old"]["label"] == "before.json" and data["new"]["label"] == "after.db"
    assert [(c["kind"], c["object"], c["table"], c["name"]) for c in data["changes"]] == [
        ("added", "table", "invoices", None),
        ("removed", "table", "legacy_newsletter_2019", None),
        ("removed", "index", "orders", "ix_orders_user"),
        ("added", "index", "orders", "ix_orders_created"),
        ("changed", "index", "reviews", "ix_reviews_by_user"),
        ("added", "column", "users", "phone"),
    ]
    assert [(f["rule"], f["table"], f["severity"]) for f in data["new_findings"]] == [
        ("fk-without-index", "invoices", "medium")]
    assert sorted((f["rule"], f["table"]) for f in data["resolved_findings"]) == [
        ("orphan-table", "legacy_newsletter_2019"), ("redundant-index", "orders")]


def test_demo_migration_fail_on(migrated, capsys):
    snapshot, _, new = migrated
    assert main(["diff", str(snapshot), str(new), "--fail-on", "medium"]) == 1
    # the demo already has high findings, but this change brought none
    assert main(["diff", str(snapshot), str(new), "--fail-on", "high"]) == 0
    assert main(["diff", str(snapshot), str(new), "--fail-on", "medium", "--ignore", "fk-without-index"]) == 0


def test_demo_migration_text_and_markdown(migrated, capsys):
    snapshot, old, new = migrated
    capsys.readouterr()
    main(["diff", str(old), str(new), "-v"])  # two SQLite files
    out = capsys.readouterr().out
    assert "+ table invoices (3 columns, 1 foreign key)" in out
    assert "~ index ix_reviews_by_user: renamed ix_reviews_user_id → ix_reviews_by_user" in out
    assert 'CREATE INDEX "ix_invoices_order_id" ON "invoices" ("order_id");' in out
    main(["diff", str(snapshot), str(new), "-f", "markdown"])
    md = capsys.readouterr().out
    assert md.startswith("## dbsight: schema diff")
    assert "- ➕ table `invoices` added (3 columns, 1 foreign key)" in md


def test_demo_no_changes(migrated, capsys):
    snapshot, old, _ = migrated
    capsys.readouterr()
    assert main(["diff", str(snapshot), str(old), "--fail-on", "info"]) == 0
    assert "No schema changes." in capsys.readouterr().out


def test_diff_new_defaults_to_database_url_and_hides_it(migrated, capsys, monkeypatch):
    snapshot, _, new = migrated
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{new}")
    capsys.readouterr()
    main(["diff", str(snapshot), "-f", "markdown"])
    md = capsys.readouterr().out
    assert "`before.json` → `sqlite:after.db`" in md
    assert str(new) not in md


def test_diff_exclude_applies_to_snapshots(migrated, capsys):
    snapshot, _, new = migrated
    capsys.readouterr()
    main(["diff", str(snapshot), str(new), "-f", "json", "-x", "legacy_*"])
    data = json.loads(capsys.readouterr().out)
    assert "legacy_newsletter_2019" not in {c["table"] for c in data["changes"]}
