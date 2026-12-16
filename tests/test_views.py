"""Views and materialized views: introspection, graph, rules, snapshot, exports and diff."""

import json
import sqlite3

from dbsight.analysis import analyze
from dbsight.cli import main
from dbsight.diff import diff, diff_schemas, exclude_tables
from dbsight.introspect import introspect
from dbsight.model import Column, ForeignKey, Index, Schema, Table, View
from dbsight.render import html_payload, to_diff_markdown, to_diff_text, to_dot, to_mermaid, to_text


def tbl(name, cols=("id",), pk=("id",), fks=(), rows=None):
    return Table(name, columns=[Column(c, "INTEGER", primary_key=c in pk) for c in cols],
                 primary_key=list(pk), foreign_keys=list(fks), row_count=rows)


def view(name, deps=(), sql=None, materialized=False, **kw):
    return View(name, materialized=materialized, columns=[Column("x", "INTEGER")],
                definition=sql or f"SELECT x FROM {', '.join(deps) or 'dual'}", depends_on=list(deps), **kw)


def schema(tables, views=(), **kw):
    return Schema(tables=list(tables), views=list(views), views_included=True, **kw)


# --------------------------------------------------------------------------- graph


def test_view_edges_point_from_view_to_what_it_reads():
    s = schema([tbl("users"), tbl("orders", ("id", "user_id"), fks=[ForeignKey(None, ["user_id"], "users", ["id"])])],
               [view("order_users", ["orders", "users"]), view("top", ["order_users"])])
    r = analyze(s)
    got = {(e.source, e.target) for e in r.edges if e.kind == "view"}
    assert got == {("order_users", "orders"), ("order_users", "users"), ("top", "order_users")}
    # views don't count as relationships: degree, clusters and hubs stay FK-only
    assert r.degree == {"users": 1, "orders": 1}
    assert r.components == [["orders", "users"]]
    s = r.summary()
    assert (s["relations"], s["views"], s["materialized_views"], s["view_dependencies"]) == (1, 2, 0, 3)


def test_external_dependencies_are_not_edges():
    r = analyze(schema([tbl("users")], [view("v", ["users", "auth.accounts"])]))
    assert [(e.source, e.target) for e in r.edges] == [("v", "users")]


def test_summary_without_views_is_unchanged():
    assert "views" not in analyze(Schema([tbl("users")])).summary()


# --------------------------------------------------------------------------- rules


def test_table_read_only_by_a_view_is_not_an_orphan():
    s = schema([tbl("archive", rows=0), tbl("lonely", rows=0)], [view("v", ["archive"])])
    r = analyze(s)
    assert r.orphans == ["lonely"]
    assert {f.table for f in r.findings if f.rule == "orphan-table"} == {"lonely"}


def test_table_rules_never_apply_to_views():
    # a view has no primary key, foreign keys or indexes of its own: nothing to report
    v = view("wide", ["users"])
    v.columns = [Column(f"c{i}", "TEXT") for i in range(60)]
    mv = view("mv", ["users"], materialized=True, row_count=0,
              indexes=[Index("ix_mv", ["x"], unique=True)])
    r = analyze(schema([tbl("users")], [v, mv]))
    assert not [f for f in r.findings if f.table in ("wide", "mv")]


def mat(name="mv", reads=0, deps=("users",), **kw):
    return view(name, deps, materialized=True, reads=reads, total_bytes=8192 * 4, **kw)


def test_unread_materialized_view():
    r = analyze(schema([tbl("users")], [mat()], stats_days=30))
    [f] = [f for f in r.findings if f.rule == "unread-materialized-view"]
    assert (f.severity, f.table) == ("info", "mv")
    assert "32 kB" in f.detail
    assert f.suggestion.endswith('DROP MATERIALIZED VIEW "mv";')


def test_unread_materialized_view_needs_evidence():
    def found(*views, days=30):
        r = analyze(schema([tbl("users")], views, stats_days=days))
        return [f.table for f in r.findings if f.rule == "unread-materialized-view"]

    assert found(mat(reads=5)) == []
    assert found(mat(reads=None)) == []  # no statistics (MySQL, SQLite, snapshots without stats)
    assert found(mat(), days=2) == []  # statistics too recent to judge
    assert found(view("plain", ["users"], reads=0)) == []  # plain views hold no data
    # another view reads it: those reads count as its reads, and DROP would need CASCADE
    assert found(mat(), view("on_top", ["mv"])) == []


def test_materialized_view_indexes_are_never_unused_index():
    ix = Index("ix_mv", ["x"], scans=0)
    r = analyze(schema([tbl("users")], [mat(reads=100, indexes=[ix])], stats_days=30))
    assert not [f for f in r.findings if f.rule == "unused-index"]


def found_matview_without_unique_index(*views):
    # two days of statistics: too recent to call anything unread, so the rule always applies
    r = analyze(schema([tbl("users")], views, stats_days=2))
    return [f for f in r.findings if f.rule == "matview-without-unique-index"]


def test_matview_without_unique_index_skips_a_view_nobody_reads():
    def found(*views, days=30):
        r = analyze(schema([tbl("users")], views, stats_days=days))
        return [f.table for f in r.findings if f.rule == "matview-without-unique-index"]

    assert found(mat()) == []  # unread: unread-materialized-view already says DROP
    assert found(mat(reads=5)) == ["mv"]
    assert found(mat(), view("on_top", ["mv"])) == ["mv"]  # another view reads it
    assert found(mat(reads=None)) == ["mv"]  # no usage statistics to judge
    assert found(mat(), days=2) == ["mv"]  # statistics too recent to judge


def test_matview_without_unique_index():
    [f] = found_matview_without_unique_index(mat())
    assert (f.severity, f.table) == ("low", "mv")
    assert "ACCESS EXCLUSIVE" in f.detail
    assert "sql-refreshmaterializedview.html" in f.detail
    assert f.suggestion.endswith('CREATE UNIQUE INDEX "ux_mv_columns" ON "mv" (<columns>);')


def test_matview_with_unique_index_does_not_fire():
    def found(*indexes):
        return [f.table for f in found_matview_without_unique_index(mat(indexes=list(indexes)))]

    # a plain unique index allows REFRESH MATERIALIZED VIEW CONCURRENTLY
    assert found(Index("ix_mv", ["x"], unique=True)) == []
    assert found(Index("ix_mv", ["x", "y"], unique=True, include=["z"])) == []
    # partial, expression and non-btree indexes (and non-unique ones) don't count
    assert found(Index("ix_mv", ["x"], unique=True, where="x > 0")) == ["mv"]
    assert found(Index("ix_mv", ["(lower(x))"], unique=True)) == ["mv"]
    assert found(Index("ix_mv", ["x"], unique=True, method="hash")) == ["mv"]
    assert found(Index("ix_mv", ["x"])) == ["mv"]
    assert found() == ["mv"]
    assert found_matview_without_unique_index(view("plain", ["users"])) == []


def test_matview_without_unique_index_quotes_schema_qualified_name():
    [f] = found_matview_without_unique_index(mat("reporting.mv"))
    assert f.table == "reporting.mv"
    assert f.suggestion.endswith('CREATE UNIQUE INDEX "ux_mv_columns" ON "reporting"."mv" (<columns>);')


# --------------------------------------------------------------------------- snapshot


def test_snapshot_roundtrip_keeps_views():
    s = schema([tbl("users")], [mat(indexes=[Index("ix", ["x"], unique=True)], comment="daily")])
    back = Schema.from_dict(json.loads(json.dumps(s.to_dict())))
    assert back == s


def test_old_snapshot_without_views_still_loads():
    old = Schema([tbl("users")]).to_dict()
    del old["views"], old["views_included"]
    back = Schema.from_dict(old)
    assert back.views == [] and back.views_included is False


# --------------------------------------------------------------------------- introspection


def test_sqlite_view_dependencies_are_direct_and_exact(tmp_path):
    db = tmp_path / "v.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE t (id INTEGER PRIMARY KEY, a);
        CREATE TABLE u (id INTEGER PRIMARY KEY, t_id);
        CREATE VIEW v1 AS SELECT t.id, u.id AS uid FROM t JOIN u ON u.t_id = t.id;
        -- a CTE over a view, plus a subquery on a table
        CREATE VIEW v2 AS WITH x AS (SELECT * FROM v1) SELECT * FROM x WHERE uid IN (SELECT id FROM t);
        CREATE VIEW v3 AS SELECT count(*) AS n FROM u;
        -- a column named like a table it only reads through v1
        CREATE VIEW v4 AS SELECT uid AS t FROM v1;
        CREATE VIEW v5 AS SELECT uid FROM v1 UNION SELECT n FROM v3;
        -- its table was dropped: still listed, without columns or dependencies
        CREATE VIEW broken AS SELECT * FROM nope;
    """)
    conn.close()
    s = introspect(f"sqlite:///{db}")
    deps = {v.name: v.depends_on for v in s.views}
    assert deps == {"v1": ["t", "u"], "v2": ["t", "v1"], "v3": ["u"], "v4": ["v1"],
                    "v5": ["v1", "v3"], "broken": []}
    assert s.views_included and all(not v.materialized for v in s.views)
    v3 = s.view("v3")
    assert [c.name for c in v3.columns] == ["n"] and "count(*)" in v3.definition
    assert introspect(f"sqlite:///{db}", views=False).views == []


def test_exclude_applies_to_views(demo_db):
    s = introspect(f"sqlite:///{demo_db}", exclude=["top_*"])
    assert [v.name for v in s.views] == ["order_totals"]


def test_demo_views(demo_report):
    deps = {v.name: v.depends_on for v in demo_report.schema.views}
    assert deps == {"order_totals": ["order_items", "orders", "users"], "top_customers": ["order_totals"]}


# --------------------------------------------------------------------------- outputs


def test_html_payload_and_exports():
    s = schema([tbl("users"), tbl("lonely")], [view("v", ["users"]), mat("mv", deps=["v"])])
    r = analyze(s)
    p = html_payload(r)
    assert [(v["id"], v["kind"]) for v in p["views"]] == [("v", "view"), ("mv", "materialized view")]
    assert {t["id"]: t["orphan"] for t in p["tables"]} == {"users": False, "lonely": True}
    mermaid = to_mermaid(r)
    assert "%% materialized view" in mermaid and 'users ||..o{ v : "view reads"' in mermaid
    assert 'v ||..o{ mv : "materialized view reads"' in mermaid
    dot = to_dot(r)
    assert '"mv" -> "v" [style=dotted' in dot and '"v" [shape=hexagon' in dot
    assert "1 view · 1 materialized view" in to_text(r)
    from dbsight.render import to_markdown

    assert "|\n\nViews: 1 view · 1 materialized view" in to_markdown(r)


def test_cli_no_views(demo_db, capsys):
    main(["report", str(demo_db), "-f", "json"])
    assert len(json.loads(capsys.readouterr().out)["schema"]["views"]) == 2
    main(["report", str(demo_db), "-f", "json", "--no-views"])
    out = json.loads(capsys.readouterr().out)
    assert out["schema"]["views"] == [] and "views" not in out["summary"]


# --------------------------------------------------------------------------- diff


def view_changes(old, new):
    return [(c.kind, c.object, c.table, c.detail) for c in diff_schemas(old, new) if c.object.endswith("view")]


def test_diff_views_added_removed_changed():
    users = tbl("users")
    old = schema([users], [view("a", ["users"]), view("b", ["users"], sql="SELECT 1"), view("c", ["users"])])
    new = schema([users], [view("b", ["users"], sql="SELECT  2"), view("c", ["users"], materialized=True),
                           view("d", ["users"])])
    assert view_changes(old, new) == [
        ("removed", "view", "a", "1 column, reads users"),
        ("changed", "view", "b", "definition changed"),
        ("changed", "materialized view", "c", "view → materialized view"),
        ("added", "view", "d", "1 column, reads users"),
    ]


def test_diff_ignores_whitespace_in_definitions():
    old = schema([], [view("a", sql="SELECT x\n  FROM t")])
    new = schema([], [view("a", sql="SELECT x FROM t")])
    assert view_changes(old, new) == []


def test_diff_skips_views_when_a_side_has_no_view_information():
    old = Schema([tbl("archive", rows=10)])  # e.g. a snapshot from before views were read
    new = schema([tbl("archive", rows=10)], [view("v", ["archive"])])
    d = diff(old, new)
    assert d.changes == [] and "views were not compared" in d.notes[0]
    # without this, archive's orphan-table finding would look resolved by the view
    assert d.resolved_findings == [] and d.new_findings == []


def test_diff_output_lists_view_changes():
    old = schema([tbl("users")], [view("a", ["users"], sql="SELECT id\nFROM users")])
    new = schema([tbl("users")], [view("a", ["users"], sql="SELECT id\nFROM users\nWHERE id > 1"),
                                  view("b", ["users"])])
    d = diff(old, new)
    assert d.summary()["views_added"] == 1 and d.summary()["views_changed"] == 1
    assert d.tables("changed") == []
    text = to_diff_text(d, verbose=True)
    assert "2 views: 1 added · 0 removed · 1 changed (2 changes)" in text and "0 tables" not in text
    assert "~ view a (definition changed)" in text and "+WHERE id > 1" in text
    assert "+ view b (1 column, reads users)" in text
    md = to_diff_markdown(d)
    assert "|\n\nViews: 1 added" in md  # a blank line, or the line joins the table
    assert "- ✏️ view `a` changed (definition changed)" in md and "  +WHERE id > 1" in md


def test_exclude_tables_filters_views_too():
    s = exclude_tables(schema([tbl("users")], [view("tmp_v", ["users"]), view("v", ["users"])]), ["tmp_*"])
    assert [v.name for v in s.views] == ["v"]
