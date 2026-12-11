from conftest import rules_for

from dbsight.analysis import Edge, analyze, connected_components, strongly_connected
from dbsight.model import Column, ForeignKey, Index, Schema, Table


def tbl(name, cols=("id",), pk=("id",), fks=(), indexes=(), rows=None):
    return Table(
        name=name,
        columns=[Column(c, "INTEGER", primary_key=c in pk) for c in cols],
        primary_key=list(pk),
        foreign_keys=list(fks),
        indexes=list(indexes),
        row_count=rows,
    )


# ----------------------------------------------------------------- demo database


def test_demo_summary(demo_report):
    s = demo_report.summary()
    assert s["tables"] == 26
    assert s["relations"] == 25
    assert s["inferred_relations"] == 2
    assert s["clusters"] == 2


def test_demo_orphans(demo_report):
    assert demo_report.orphans == ["audit_log", "feature_flags", "import_tmp", "legacy_newsletter_2019", "wishlists"]
    sev = {f.table: f.severity for f in rules_for(demo_report, "orphan-table")}
    assert sev["legacy_newsletter_2019"] == "high"  # empty and isolated
    assert sev["audit_log"] == "medium"  # isolated but holds data
    assert sev["wishlists"] == "low"  # isolated but has inferred relations


def test_demo_missing_pk(demo_report):
    assert {f.table for f in rules_for(demo_report, "no-primary-key")} == {"audit_log", "import_tmp"}


def test_demo_fk_without_index(demo_report):
    titles = {f.title for f in rules_for(demo_report, "fk-without-index")}
    assert "Foreign key `order_items(order_id)` has no index" in titles
    # covered by the composite primary key (product_id, warehouse_id): no finding
    assert "Foreign key `inventory(product_id)` has no index" not in titles
    # covered by an explicit index
    assert not any("addresses(user_id)" in t for t in titles)


def test_demo_inferred(demo_report):
    inferred = {(e.source, e.target, e.columns[0]) for e in demo_report.edges if e.kind == "inferred"}
    assert inferred == {("wishlists", "users", "user_id"), ("wishlists", "products", "product_id")}


def test_demo_type_mismatch_and_redundant_index(demo_report):
    assert [f.table for f in rules_for(demo_report, "fk-type-mismatch")] == ["payments"]
    redundant = rules_for(demo_report, "redundant-index")
    assert len(redundant) == 1 and "ix_orders_user`" in redundant[0].title


def test_demo_cycle_and_island(demo_report):
    cycle = rules_for(demo_report, "circular-dependency")
    assert cycle and cycle[0].tables == ["departments", "employees"]
    island = rules_for(demo_report, "isolated-cluster")
    assert island and island[0].tables == ["departments", "employees"]


def test_findings_sorted_by_severity(demo_report):
    order = ["high", "medium", "low", "info"]
    sev = [order.index(f.severity) for f in demo_report.findings]
    assert sev == sorted(sev)


def test_sqlite_suggestions_are_annotated(demo_report):
    f = rules_for(demo_report, "inferred-relation")[0]
    assert f.suggestion.startswith("-- SQLite")


# ----------------------------------------------------------------- unit rules


def test_no_findings_for_clean_schema():
    schema = Schema(tables=[
        tbl("users"),
        tbl("posts", cols=("id", "user_id"),
            fks=[ForeignKey(None, ["user_id"], "users", ["id"])],
            indexes=[Index("ix_posts_user_id", ["user_id"])]),
    ])
    assert analyze(schema).findings == []


def test_inferred_relation_naming_variants():
    schema = Schema(tables=[
        tbl("categories"), tbl("addresses"), tbl("status"),
        tbl("items", cols=("id", "category_id", "addressId", "status_id", "unrelated_id")),
    ])
    report = analyze(schema)
    targets = {e.columns[0]: e.target for e in report.edges if e.kind == "inferred"}
    assert targets == {"category_id": "categories", "addressId": "addresses", "status_id": "status"}


def test_unique_prefix_index_is_not_redundant():
    t = tbl("t", cols=("id", "a", "b"), indexes=[Index("u_a", ["a"], unique=True), Index("ix_ab", ["a", "b"])])
    assert not [f for f in analyze(Schema(tables=[t])).findings if f.rule == "redundant-index"]


def test_duplicate_index_is_redundant():
    t = tbl("t", cols=("id", "a"), indexes=[Index("ix1", ["a"]), Index("ix2", ["a"])])
    found = [f for f in analyze(Schema(tables=[t])).findings if f.rule == "redundant-index"]
    assert len(found) == 1


def test_mysql_quoting():
    schema = Schema(dialect="mysql", tables=[
        tbl("users"),
        tbl("posts", cols=("id", "user_id"), fks=[ForeignKey(None, ["user_id"], "users", ["id"])]),
    ])
    f = next(f for f in analyze(schema).findings if f.rule == "fk-without-index")
    assert f.suggestion == "CREATE INDEX `ix_posts_user_id` ON `posts` (`user_id`);"


def test_ignore_rules():
    schema = Schema(tables=[tbl("lonely", pk=())])
    report = analyze(schema, ignore=["no-primary-key"])
    assert {f.rule for f in report.findings} == {"orphan-table"}


def test_fk_to_excluded_table_is_dropped():
    schema = Schema(tables=[tbl("a", cols=("id", "b_id"), fks=[ForeignKey(None, ["b_id"], "b", ["id"])])])
    report = analyze(schema)
    assert report.edges == []


def test_graph_algorithms():
    ids = ["a", "b", "c", "d", "e"]
    edges = [Edge("a", "b", [], []), Edge("b", "c", [], []), Edge("c", "a", [], []), Edge("d", "e", [], [])]
    assert connected_components(ids, edges) == [["a", "b", "c"], ["d", "e"]]
    assert strongly_connected(ids, edges) == [["a", "b", "c"]]


def test_schema_roundtrip(demo_report):
    data = demo_report.schema.to_dict()
    again = Schema.from_dict(data)
    assert again.to_dict() == data


# ----------------------------------------------------------------- index subtleties
# Regression tests for false positives found on a real PostgreSQL database.


def _redundant(t):
    return [f.title for f in analyze(Schema(tables=[t])).findings if f.rule == "redundant-index"]


def test_full_index_not_redundant_with_partial_one():
    # (scheduled_at) is NOT covered by (scheduled_at) WHERE is_test
    t = tbl("meetings", cols=("id", "scheduled_at"), indexes=[
        Index("ix_scheduled", ["scheduled_at"]),
        Index("ix_scheduled_test", ["scheduled_at"], where="is_test"),
    ])
    assert _redundant(t) == []


def test_partial_index_not_redundant_with_full_one():
    t = tbl("t", cols=("id", "a", "b"), indexes=[
        Index("ix_a_open", ["a"], where="closed_at IS NULL"),
        Index("ix_ab", ["a", "b"]),
    ])
    assert _redundant(t) == []


def test_partial_indexes_with_same_predicate_are_compared():
    t = tbl("t", cols=("id", "a", "b"), indexes=[
        Index("ix_a", ["a"], where="active"),
        Index("ix_ab", ["a", "b"], where="active"),
    ])
    assert _redundant(t) == ["Index `ix_a` on `t` is redundant"]


def test_gin_and_include_indexes_are_not_redundant():
    t = tbl("t", cols=("id", "a", "b"), indexes=[
        Index("ix_a_gin", ["a"], method="gin"),
        Index("ix_a_incl", ["a"], include=["b"]),
        Index("ix_ab", ["a", "b"]),
    ])
    assert _redundant(t) == []


def test_expression_parts_never_match_columns():
    # (utm_source, COALESCE(x)) must not make (x) or (utm_source, x) look redundant
    t = tbl("t", cols=("id", "utm_source", "x"), indexes=[
        Index("ix_unique", ["utm_source", "(COALESCE(x, ''::text))"], unique=True),
        Index("ix_src_x", ["utm_source", "x"]),
    ])
    assert _redundant(t) == []
    # ...but the plain leading column is still a usable prefix
    t.indexes.append(Index("ix_src", ["utm_source"]))
    assert _redundant(t) == ["Index `ix_src` on `t` is redundant"]


def test_partial_or_gin_index_does_not_cover_fk():
    def schema(ix):
        return Schema(tables=[
            tbl("users"),
            tbl("posts", cols=("id", "user_id"), fks=[ForeignKey(None, ["user_id"], "users", ["id"])], indexes=[ix]),
        ])
    for ix in (Index("p", ["user_id"], where="deleted_at IS NULL"), Index("g", ["user_id"], method="gin")):
        assert any(f.rule == "fk-without-index" for f in analyze(schema(ix)).findings)
    assert not any(f.rule == "fk-without-index" for f in analyze(schema(Index("b", ["user_id"]))).findings)


def test_old_snapshots_still_load():
    old = {"tables": [{"name": "t", "columns": [], "indexes": [{"name": "ix", "columns": ["a"], "unique": False}]}]}
    assert Schema.from_dict(old).tables[0].indexes[0].where is None


def test_is_not_null_partial_index_covers_fk():
    schema = Schema(tables=[
        tbl("clients"),
        tbl("meetings", cols=("id", "client_id"), fks=[ForeignKey(None, ["client_id"], "clients", ["id"])],
            indexes=[Index("meetings_client_id", ["client_id"], where="(client_id IS NOT NULL)")]),
    ])
    assert not any(f.rule == "fk-without-index" for f in analyze(schema).findings)


def test_fk_without_index_severity_depends_on_table_size():
    def sev(rows):
        schema = Schema(tables=[
            tbl("users"),
            tbl("posts", cols=("id", "user_id"), fks=[ForeignKey(None, ["user_id"], "users", ["id"])], rows=rows),
        ])
        return next(f.severity for f in analyze(schema).findings if f.rule == "fk-without-index")
    assert sev(50) == "low"
    assert sev(50_000) == "medium"
    assert sev(None) == "medium"  # unknown size: don't downplay it


def test_empty_orphan_in_use_is_not_called_dead():
    def orphan(rows, activity):
        t = tbl("job_queue", rows=rows)
        t.activity = activity
        return next(f for f in analyze(Schema(tables=[t])).findings if f.rule == "orphan-table")
    busy = orphan(0, 86_000)
    assert busy.severity == "medium" and busy.suggestion is None and "in use" in busy.title
    dead = orphan(0, 0)
    assert dead.severity == "high" and "DROP TABLE" in dead.suggestion and "no reads or writes" in dead.detail
    assert orphan(0, None).severity == "high"  # no activity data (SQLite, MySQL)
