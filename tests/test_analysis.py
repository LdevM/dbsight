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


def test_demo_no_pk_suggestions_have_no_placeholder(demo_report):
    found = rules_for(demo_report, "no-primary-key")
    assert {f.table for f in found} == {"audit_log", "import_tmp"}
    for f in found:  # neither demo table has a usable candidate: a surrogate key
        assert "<column>" not in f.suggestion
        assert 'ADD COLUMN "id" INTEGER PRIMARY KEY;' in f.suggestion


def _pk_suggestion(table, dialect="postgresql"):
    report = analyze(Schema(dialect=dialect, tables=[table]))
    return next(f.suggestion for f in report.findings if f.rule == "no-primary-key")


def _no_pk_table(cols, indexes=()):
    return Table(name="t", columns=cols, indexes=list(indexes))


def test_no_pk_suggestion_uses_unique_not_null_index():
    code = [Column("code", "TEXT", nullable=False)]
    ix = Index("u_t_code", ["code"], unique=True)
    assert _pk_suggestion(_no_pk_table(code, [ix])) == \
        'ALTER TABLE "t" ADD PRIMARY KEY ("code");'
    assert _pk_suggestion(_no_pk_table(code, [Index(None, ["code"], unique=True)])) == \
        'ALTER TABLE "t" ADD PRIMARY KEY ("code");'
    # Never USING INDEX: PostgreSQL rejects it for an index that backs a UNIQUE
    # constraint ("already associated with a constraint"), so always name the columns.
    backed = Index("a_code_key", ["code"], unique=True)
    assert _pk_suggestion(_no_pk_table(code, [backed])) == \
        'ALTER TABLE "t" ADD PRIMARY KEY ("code");'
    assert _pk_suggestion(_no_pk_table(code, [ix]), dialect="mysql") == \
        "ALTER TABLE `t` ADD PRIMARY KEY (`code`);"
    pair = [Column("a", "INTEGER", nullable=False), Column("b", "INTEGER", nullable=False)]
    assert _pk_suggestion(_no_pk_table(pair, [Index("u_ab", ["a", "b"], unique=True)]), dialect="mysql") == \
        "ALTER TABLE `t` ADD PRIMARY KEY (`a`, `b`);"


def test_no_pk_suggestion_skips_indexes_that_cannot_be_pk():
    code = [Column("code", "TEXT", nullable=False)]
    bad = [
        _no_pk_table([Column("code", "TEXT", nullable=True)], [Index("u", ["code"], unique=True)]),
        _no_pk_table(code, [Index("u", ["code"], unique=True, where="code IS NOT NULL")]),
        _no_pk_table(code, [Index("u", ["(lower(code))"], unique=True)]),
        _no_pk_table(code, [Index("u", ["code"], unique=True, method="gin")]),
        _no_pk_table([*code, Column("other", "TEXT", nullable=False)],
                     [Index("u", ["code"], unique=True, include=["other"])]),
    ]
    for t in bad:
        suggestion = _pk_suggestion(t)
        assert "USING INDEX" not in suggestion and 'PRIMARY KEY ("code")' not in suggestion
        assert "GENERATED ALWAYS AS IDENTITY" in suggestion  # falls through to a surrogate


def test_no_pk_suggestion_uses_not_null_id():
    t = _no_pk_table([Column("id", "INTEGER", nullable=False), Column("name", "TEXT")])
    assert _pk_suggestion(t) == 'ALTER TABLE "t" ADD PRIMARY KEY ("id");'
    assert _pk_suggestion(t, dialect="mysql") == "ALTER TABLE `t` ADD PRIMARY KEY (`id`);"


def test_no_pk_suggestion_makes_nullable_id_not_null_first():
    t = _no_pk_table([Column("id", "INTEGER", nullable=True)])
    assert _pk_suggestion(t) == (
        '-- check "id" for NULLs and duplicates first\n'
        'ALTER TABLE "t" ALTER COLUMN "id" SET NOT NULL;\n'
        'ALTER TABLE "t" ADD PRIMARY KEY ("id");')
    assert _pk_suggestion(t, dialect="mysql") == (
        "-- check `id` for NULLs and duplicates first\n"
        "ALTER TABLE `t` MODIFY COLUMN `id` INTEGER NOT NULL;\n"
        "ALTER TABLE `t` ADD PRIMARY KEY (`id`);")


def test_no_pk_suggestion_adds_surrogate_key():
    t = _no_pk_table([Column("name", "TEXT")])
    assert _pk_suggestion(t) == (
        "-- if a natural key is preferred, check it for duplicates first\n"
        "-- adding an identity column rewrites the table under an ACCESS EXCLUSIVE lock; "
        "on a big table, schedule it\n"
        'ALTER TABLE "t" ADD COLUMN "id" bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY;')
    assert _pk_suggestion(t, dialect="mysql") == (
        "-- if a natural key is preferred, check it for duplicates first\n"
        "ALTER TABLE `t` ADD COLUMN `id` bigint AUTO_INCREMENT PRIMARY KEY;")
    sqlite = _pk_suggestion(t, dialect="sqlite")
    assert sqlite.startswith("-- SQLite: apply by recreating the table")
    assert 'ADD COLUMN "id" INTEGER PRIMARY KEY;' in sqlite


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


# ----------------------------------------------------------------- usage statistics


def _used(t, reads, writes=0):
    t.reads, t.activity = reads, reads + writes
    return t


def _findings(schema, rule):
    return [f for f in analyze(schema).findings if f.rule == rule]


def test_unused_index_is_reported_with_concurrent_drop():
    t = _used(tbl("orders", cols=("id", "status"), rows=50_000,
                  indexes=[Index("ix_orders_status", ["status"], scans=0)]), reads=900)
    [f] = _findings(Schema(tables=[t], dialect="postgresql", stats_days=40), "unused-index")
    assert f.severity == "low" and "40 days" in f.detail and "replicas" in f.detail
    assert f.suggestion.endswith('DROP INDEX CONCURRENTLY "ix_orders_status";')


def test_no_concurrent_drop_on_a_partitioned_table():
    # PostgreSQL: "cannot drop partitioned index concurrently" (#11)
    t = _used(tbl("events", cols=("id", "kind"), rows=50_000,
                  indexes=[Index("ix_events_kind", ["kind"], scans=0)]), reads=900)
    t.partitioned = True
    [f] = _findings(Schema(tables=[t], dialect="postgresql", stats_days=40), "unused-index")
    assert f.suggestion.endswith('DROP INDEX "ix_events_kind";') and "locks the table" in f.suggestion

    # same for the unused partial index that fk-without-index replaces (#25)
    t = _used(tbl("events", cols=("id", "user_id"), rows=50_000, fks=[ForeignKey(None, ["user_id"], "users", ["id"])],
                  indexes=[Index("ix_live", ["user_id"], where="deleted_at IS NULL", scans=0)]), reads=900)
    t.partitioned = True
    [f] = _findings(Schema(tables=[tbl("users"), t], dialect="postgresql", stats_days=40), "fk-without-index")
    assert f.suggestion.endswith('-- DROP INDEX "ix_live";') and "locks the table" in f.suggestion


def test_unused_index_skips_what_it_cannot_judge():
    def found(ix, reads=900, days=40):
        t = _used(tbl("orders", cols=("id", "status"), indexes=[ix]), reads=reads)
        return bool(_findings(Schema(tables=[t], dialect="postgresql", stats_days=days), "unused-index"))

    assert found(Index("ix", ["status"], scans=0))
    assert found(Index("ix", ["status"], scans=0), days=None)  # statistics never reset
    assert not found(Index("ix", ["status"], scans=3))
    assert not found(Index("ix", ["status"], scans=None))  # no stats / backs a constraint
    assert not found(Index("ix", ["status"], scans=0, unique=True))
    assert not found(Index("ix", ["status"], scans=0), days=2)  # counters too young
    assert not found(Index("ix", ["status"], scans=0), reads=0)  # whole table unread


def test_unused_index_keeps_the_only_index_of_a_foreign_key():
    fk = ForeignKey(None, ["user_id"], "users", ["id"])
    only = tbl("posts", cols=("id", "user_id"), fks=[fk], indexes=[Index("ix_user", ["user_id"], scans=0)])
    schema = Schema(tables=[tbl("users"), _used(only, reads=10)], dialect="postgresql")
    assert not _findings(schema, "unused-index")

    both = tbl("posts", cols=("id", "user_id", "created"), fks=[fk], indexes=[
        Index("ix_user", ["user_id"], scans=0), Index("ix_user_created", ["user_id", "created"], scans=5)])
    schema = Schema(tables=[tbl("users"), _used(both, reads=10)], dialect="postgresql")
    # ix_user is a prefix of ix_user_created: reported once, as redundant, not twice
    assert not _findings(schema, "unused-index")
    assert [f.title for f in _findings(schema, "redundant-index")] == ["Index `ix_user` on `posts` is redundant"]


def test_unread_table():
    def finding(rows, reads, writes, days=30):
        t = _used(tbl("events", rows=rows), reads, writes)
        found = _findings(Schema(tables=[t], dialect="postgresql", stats_days=days), "unread-table")
        return found[0] if found else None

    write_only = finding(5_000, 0, 1_200)
    assert write_only.severity == "info" and "audit logs" in write_only.detail
    untouched = finding(5_000, 0, 0)
    assert untouched.severity == "low" and "~5,000 rows" in untouched.detail
    assert finding(0, 0, 0) is None  # empty and untouched: orphan-table / empty-table cover it
    assert finding(5_000, 7, 1_200) is None
    assert finding(5_000, 0, 1_200, days=1) is None
    assert not _findings(Schema(tables=[tbl("events", rows=5_000)]), "unread-table")  # no stats (SQLite, MySQL)


def test_usage_stats_roundtrip():
    t = _used(tbl("t", indexes=[Index("ix", ["id"], scans=4)]), reads=3, writes=2)
    back = Schema.from_dict(Schema(tables=[t], stats_days=12.5).to_dict())
    assert back.stats_days == 12.5 and back.tables[0].reads == 3 and back.tables[0].indexes[0].scans == 4


def test_findings_do_not_claim_when_something_was_last_used():
    # unused-index only fires at scans == 0, so last_scan is always NULL there;
    # falling back to the table's last_read would misattribute it to the index.
    # unread-table likewise has no last-read time. Timestamps are shown in the
    # HTML details panel only, never in finding text.
    ix = Index("ix_orders_status", ["status"], scans=0)
    t = _used(tbl("orders", cols=("id", "status"), indexes=[ix]), reads=900)
    t.last_read = "2026-01-01T03:04:05+00:00"
    [f] = _findings(Schema(tables=[t], dialect="postgresql", stats_days=40), "unused-index")
    assert "last used" not in f.detail

    ix.last_scan = "2026-01-02T03:04:05+00:00"
    [f] = _findings(Schema(tables=[t], dialect="postgresql", stats_days=40), "unused-index")
    assert "last used" not in f.detail

    events = _used(tbl("events", rows=5_000), 0, 1_200)
    events.last_read = "2026-01-01T03:04:05+00:00"
    [f] = _findings(Schema(tables=[events], dialect="postgresql", stats_days=30), "unread-table")
    assert "last used" not in f.detail


def test_last_use_timestamps_roundtrip_and_old_snapshots():
    t = _used(tbl("t", indexes=[Index("ix", ["id"], last_scan="2026-01-02T03:04:05+00:00")]), reads=3)
    t.last_read = "2026-01-01T03:04:05+00:00"
    back = Schema.from_dict(Schema(tables=[t]).to_dict())
    assert back.tables[0].last_read == "2026-01-01T03:04:05+00:00"
    assert back.tables[0].indexes[0].last_scan == "2026-01-02T03:04:05+00:00"
    old = Schema.from_dict({"tables": [{"name": "t", "indexes": [{"name": "ix", "columns": ["id"]}]}]})
    assert old.tables[0].last_read is None and old.tables[0].indexes[0].last_scan is None


# ----------------------------------------------------------------- sizes on disk


def test_human_bytes():
    from dbsight.analysis import human_bytes

    assert [human_bytes(n) for n in (0, 900, 1024, 8192, 1536, 3 * 1024**2, 5 * 1024**3)] == [
        "0 bytes", "900 bytes", "1 kB", "8 kB", "1.5 kB", "3 MB", "5 GB"]


def test_index_findings_say_how_much_space_they_free():
    ix = Index("ix_orders_status", ["status"], scans=0, size_bytes=48 * 1024**2)
    t = _used(tbl("orders", cols=("id", "status"), indexes=[ix]), reads=900)
    [f] = _findings(Schema(tables=[t], dialect="postgresql", stats_days=40), "unused-index")
    assert f.detail.endswith("Dropping it frees ~48 MB.") and f.severity == "low"

    dup = tbl("t", cols=("id", "a"), indexes=[Index("ix1", ["a"], size_bytes=2048), Index("ix2", ["a"])])
    [f] = _findings(Schema(tables=[dup]), "redundant-index")
    assert "ix2" in f.title and "frees" not in f.detail  # unknown size: no claim
    dup.indexes.reverse()
    [f] = _findings(Schema(tables=[dup]), "redundant-index")
    assert "ix1" in f.title and f.detail.endswith("Dropping it frees ~2 kB.") and f.severity == "low"


def test_unread_table_mentions_its_size():
    t = _used(tbl("events", rows=5_000), 0, 0)
    t.total_bytes = 3 * 1024**3
    [f] = _findings(Schema(tables=[t], dialect="postgresql", stats_days=30), "unread-table")
    assert f.detail.endswith("It takes 3 GB on disk.") and f.severity == "low"


def test_sizes_and_notes_roundtrip():
    t = tbl("t", indexes=[Index("ix", ["id"], size_bytes=8192)])
    t.total_bytes, t.index_bytes = 40960, 16384
    back = Schema.from_dict(Schema(tables=[t], notes=["no grant"]).to_dict())
    bt = back.tables[0]
    assert (bt.total_bytes, bt.index_bytes, bt.indexes[0].size_bytes, back.notes) == (40960, 16384, 8192, ["no grant"])
    old = Schema.from_dict({"tables": [{"name": "t", "indexes": [{"name": "ix", "columns": ["id"]}]}]})
    assert old.tables[0].total_bytes is None and old.tables[0].indexes[0].size_bytes is None and old.notes == []


def test_sqlite_sizes_from_dbstat(demo_db):
    from dbsight.introspect import introspect

    schema = introspect(f"sqlite:///{demo_db}")
    orders = schema.table("cart_items")
    [ix] = [ix for ix in orders.indexes if ix.name == "ix_cart_items_product_id"]
    assert 0 < ix.size_bytes <= orders.index_bytes < orders.total_bytes
    assert all(t.total_bytes for t in schema.tables) and schema.notes == []
    assert all(t.total_bytes is None for t in introspect(f"sqlite:///{demo_db}", stats=False).tables)


class _FailingConn:
    """Stands in for a connection whose statistics queries fail with ``error``."""

    def __init__(self, error):
        self.error = error

    def execute(self, *args, **kwargs):
        raise RuntimeError(self.error)

    def rollback(self):
        pass


def test_missing_size_sources_are_explained():
    from sqlalchemy import text

    from dbsight.introspect import MYSQL_INDEX_STATS_NOTE, SQLITE_DBSTAT_NOTE, _mysql_index_sizes, _sqlite_sizes

    schema = Schema(tables=[tbl("t", indexes=[Index("ix", ["id"])])])
    _mysql_index_sizes(_FailingConn("(1142, \"SELECT command denied to user 'app'@'%' for table "
                                    "'innodb_index_stats'\")"), schema, None, text)
    _sqlite_sizes(_FailingConn("no such table: dbstat"), schema, text)
    assert schema.notes == [MYSQL_INDEX_STATS_NOTE, SQLITE_DBSTAT_NOTE]
    assert schema.tables[0].indexes[0].size_bytes is None

    quiet = Schema(tables=[tbl("t")])
    _mysql_index_sizes(_FailingConn("Table 'mysql.innodb_index_stats' doesn't exist"), quiet, None, text)
    assert quiet.notes == []  # not a permission problem: nothing the user can grant


def test_unused_index_skips_tiny_tables_where_a_sequential_scan_is_cheaper():
    # Postgres reads twelve rows faster than it uses any index, so "never scanned" says
    # nothing about whether the index will be useful once the table grows (#26).
    tiny = _used(tbl("lookups", cols=("id", "code"), rows=12,
                     indexes=[Index("ix_lookups_code", ["code"], scans=0)]), reads=900)
    assert not _findings(Schema(tables=[tiny], dialect="postgresql", stats_days=40), "unused-index")

    grown = _used(tbl("lookups", cols=("id", "code"), rows=50_000,
                      indexes=[Index("ix_lookups_code", ["code"], scans=0)]), reads=900)
    assert _findings(Schema(tables=[grown], dialect="postgresql", stats_days=40), "unused-index")


def test_unused_index_reports_a_bloated_index_on_a_tiny_table():
    # e.g. a queue that is emptied all the time: few rows, but the index kept its size
    def found(size):
        queue = _used(tbl("queue", cols=("id", "code"), rows=12,
                          indexes=[Index("ix_queue_code", ["code"], scans=0, size_bytes=size)]), reads=900)
        return _findings(Schema(tables=[queue], dialect="postgresql", stats_days=40), "unused-index")

    assert found(500 * 1024 * 1024)
    assert found(1024 * 1024)
    assert not found(16 * 1024)
    assert not found(None)  # size unknown: nothing shows it is bloated


SOFT_DELETE = "(parent_id IS NOT NULL) AND (deleted_at IS NULL)"


def _soft_delete_schema(scans, days=40, rows=50_000, **index):
    ix = Index("notes_parent_idx", ["parent_id", "created_at"], scans=scans, **{"where": SOFT_DELETE, **index})
    notes = _used(tbl("notes", cols=("id", "parent_id", "created_at", "deleted_at"), rows=rows, indexes=[ix],
                      fks=[ForeignKey(None, ["parent_id"], "parents", ["id"])]), reads=900)
    return Schema(tables=[tbl("parents"), notes], dialect="postgresql", stats_days=days)


def _index_findings(schema):
    return [f for f in analyze(schema).findings if f.rule in ("fk-without-index", "unused-index")]


def test_unused_partial_index_on_fk_columns_gives_one_fix():
    [f] = _index_findings(_soft_delete_schema(scans=0, size_bytes=9 * 1024 * 1024))
    assert (f.rule, f.severity, f.subject) == ("fk-without-index", "medium", "notes(parent_id)")
    assert "only a partial index" in f.title and SOFT_DELETE in f.detail
    assert "40 days" in f.detail and "replicas" in f.detail and "9 MB" in f.detail
    assert f.suggestion.splitlines() == [
        'CREATE INDEX "ix_notes_parent_id" ON "notes" ("parent_id");',
        "-- then, after checking replicas and rare jobs, drop the unused partial index:",
        '-- DROP INDEX CONCURRENTLY "notes_parent_idx";',
    ]


def test_partial_index_on_fk_columns_is_kept_unless_known_to_be_unused():
    for schema in (_soft_delete_schema(scans=50), _soft_delete_schema(scans=None),
                   _soft_delete_schema(scans=0, days=2), _soft_delete_schema(scans=0, unique=True)):
        [f] = _index_findings(schema)
        assert f.rule == "fk-without-index" and "`notes_parent_idx` starts with these columns" in f.detail
        assert "DROP" not in f.suggestion and "no scans" not in f.detail


def test_unused_index_stays_when_fk_without_index_does_not_mention_it():
    # another index covers the FK
    covered = _soft_delete_schema(scans=0)
    covered.tables[1].indexes.append(Index("full", ["parent_id"], scans=9))
    assert [f.rule for f in _index_findings(covered)] == ["unused-index"]
    # partial, but doesn't start with the FK columns
    other = _soft_delete_schema(scans=0)
    other.tables[1].indexes[0].columns = ["created_at", "parent_id"]
    assert sorted(f.rule for f in _index_findings(other)) == ["fk-without-index", "unused-index"]


def test_replacing_a_partial_index_is_still_offered_as_a_first_step():
    from dbsight.present import top_actions

    schema = _soft_delete_schema(scans=0)
    schema.tables.append(tbl("audit_log", pk=(), rows=10))
    report = analyze(schema)
    assert len(report.findings) > 2  # "start here" only shows up when it is shorter than the report
    assert "fk-without-index" in [f.rule for f in top_actions(report, report.findings, 2)]
