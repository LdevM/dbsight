"""dbsight context (Markdown for AI assistants) and stable finding ids."""

import copy
import json
import re

import pytest
from test_analysis import tbl

import dbsight.analysis as analysis
from dbsight.analysis import Finding, Ignore, Thresholds, analyze, assign_ids
from dbsight.cli import main
from dbsight.config import ConfigError, load_config
from dbsight.context import ContextOptions, compact, estimate_tokens, short_type, to_context
from dbsight.model import Column, ForeignKey, Index, Schema, Table, View
from dbsight.render import to_json, to_markdown, to_text

ID = re.compile(r"F-[0-9a-hjkmnp-tv-z]{5,}")


@pytest.fixture(autouse=True)
def isolated_cwd(tmp_path, monkeypatch):
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    return tmp_path / "work"


def fk(col, target, **kw):
    return ForeignKey(None, [col], target, ["id"], **kw)


def shop(schema=None):
    """users <- orders <- order_items -> products, plus an unrelated island."""
    p = f"{schema}." if schema else ""
    def t(name, cols=("id",), fks=(), **kw):
        table = tbl(name, cols, fks=fks, **kw)
        table.schema = schema
        return table
    return Schema([
        t("users", ("id", "email"), rows=1000),
        t("orders", ("id", "user_id"), fks=[fk("user_id", f"{p}users")], rows=50_000),
        t("order_items", ("id", "order_id", "product_id"),
          fks=[fk("order_id", f"{p}orders"), fk("product_id", f"{p}products")], rows=200_000),
        t("products", ("id", "name"), rows=300),
        t("logs", ("line",), pk=(), rows=10),
    ], dialect="postgresql")


# ---------------------------------------------------------------- stable ids


def test_every_finding_gets_a_short_unique_id(demo_report):
    ids = [f.id for f in demo_report.findings]
    assert all(ID.fullmatch(i) for i in ids)
    assert len(set(ids)) == len(ids)


def test_ids_are_the_same_on_every_run(demo_report):
    again = analyze(copy.deepcopy(demo_report.schema))
    assert [f.id for f in again.findings] == [f.id for f in demo_report.findings]


def test_ids_survive_unrelated_changes_and_new_statistics():
    before = {f.subject or f.table: f.id for f in analyze(shop()).findings}
    s = shop()
    s.tables.append(tbl("coupons", rows=5))
    for t in s.tables:
        t.row_count = (t.row_count or 0) * 7 + 1  # traffic changed, structure didn't
    after = {f.subject or f.table: f.id for f in analyze(s).findings}
    assert before and all(after[k] == v for k, v in before.items())


def test_the_same_key_twice_still_gets_two_ids():
    fs = [Finding("fk-without-index", "medium", "t", "x", "y", subject="t(a)") for _ in range(2)]
    assign_ids(fs)
    assert fs[0].id != fs[1].id


def test_clashing_ids_grow_until_they_differ(monkeypatch):
    monkeypatch.setattr(analysis, "ID_LENGTH", 1)  # 32 values for 100 findings: clashes for sure
    fs = [Finding("no-primary-key", "high", f"t{i}", "x", "y") for i in range(100)]
    assign_ids(fs)
    assert len({f.id for f in fs}) == 100
    assert all(f.id.startswith("F-") for f in fs)


def test_ids_show_in_json_text_and_markdown(demo_report):
    f = demo_report.findings[0]
    data = json.loads(to_json(demo_report))
    assert data["findings"][0]["id"] == f.id
    assert f.id in to_text(demo_report) and f.id in to_markdown(demo_report)


def test_ignored_findings_keep_their_id():
    full = {f.table: f.id for f in analyze(shop()).findings if f.rule == "no-primary-key"}
    r = analyze(shop(), ignore=[Ignore("no-primary-key", reason="append-only")])
    assert {i.finding.table: i.finding.id for i in r.ignored if i.finding.rule == "no-primary-key"} == full


# ---------------------------------------------------------------- not checked


def test_rules_without_data_are_reported_as_not_checked():
    r = analyze(shop())
    assert set(r.not_checked) == {"unused-index", "unread-table", "unread-materialized-view",
                                  "matview-without-unique-index"}
    s = shop()
    for t in s.tables:
        t.reads, t.activity = 5, 5
    s.stats_days, s.views_included = 2, True
    r = analyze(s, thresholds=Thresholds(min_stats_days=7))
    assert "2 days" in r.not_checked["unused-index"] and "unread-materialized-view" in r.not_checked
    assert "matview-without-unique-index" not in r.not_checked  # views were read
    s.stats_days = 30
    assert analyze(s).not_checked == {}
    assert json.loads(to_json(r))["not_checked"] == r.not_checked


# ---------------------------------------------------------------- the document


def test_demo_context_has_every_table_view_and_finding(demo_report):
    text = to_context(demo_report)
    for t in demo_report.schema.tables:
        assert re.search(rf"^- {t.name}[ :(]", text, re.M), t.name
    for v in demo_report.schema.views:
        assert f"- {v.name} " in text
    for f in demo_report.findings:
        assert f.id in text
    assert "## Caveats" in text and text.index("## Caveats") < text.index("## Tables")
    assert estimate_tokens(text) < 3000


def test_table_line_says_types_keys_relations_and_indexes():
    t = Table("orders", "public", [
        Column("id", "BIGINT", nullable=False, primary_key=True),
        Column("user_id", "INTEGER", nullable=False),
        Column("coupon_id", "INTEGER"),
        Column("created_at", "TIMESTAMP WITH TIME ZONE", nullable=False),
        Column("tags", "TEXT[]"),
    ], ["id"], [fk("user_id", "public.users")], [
        Index("ix_open", ["created_at"], where="status <> 'done'"),
        Index("ix_tags", ["tags"], method="gin"),
        Index("ix_cov", ["user_id"], include=["created_at"]),
    ], row_count=1_234_567, reads=99, total_bytes=50 * 1024 * 1024, comment="One row per checkout.")
    users = Table("users", "public", [Column("id", "INTEGER", primary_key=True)], ["id"])
    coupons = Table("coupons", "public", [Column("id", "INTEGER", primary_key=True)], ["id"])
    text = to_context(analyze(Schema([t, users, coupons], dialect="postgresql")))
    line = next(x for x in text.splitlines() if x.startswith("- orders"))
    assert line == ("- orders (~1.2M rows, 50MB, 99 reads): id bigint PK, user_id integer! →users.id, "
                    "coupon_id integer ~→coupons.id, created_at timestamptz!, tags text[]")
    assert "  idx: (created_at) where status <> 'done'; gin(tags); (user_id) include(created_at)" in text
    assert '  "One row per checkout."' in text
    assert "schema public" in text and "public." not in text.split("## Tables")[1].split("```")[0]


def test_composite_keys_get_their_own_line():
    items = Table("cart_items", None, [Column("cart_id", "INT"), Column("product_id", "INT"), Column("n", "INT")],
                  ["cart_id", "product_id"],
                  [ForeignKey(None, ["cart_id", "product_id"], "carts", ["id", "pid"])])
    carts = Table("carts", None, [Column("id", "INT"), Column("pid", "INT")], ["id", "pid"])
    text = to_context(analyze(Schema([items, carts], dialect="sqlite")))
    assert "  PK(cart_id, product_id)" in text
    assert "  (cart_id, product_id)→carts(id, pid)" in text


def test_only_the_main_schema_loses_its_prefix():
    s = shop("app")
    s.tables.append(Table("events", "audit", [Column("id", "INT", primary_key=True)], ["id"]))
    text = to_context(analyze(s))
    assert "- orders" in text and "→users.id" in text and "- audit.events" in text
    assert "names without a schema are in app" in text


def test_full_adds_defaults_comments_actions_and_index_names():
    t = Table("orders", None, [
        Column("id", "INT", primary_key=True, nullable=False),
        Column("user_id", "INT", default="0", comment="buyer"),
    ], ["id"], [fk("user_id", "users", on_delete="CASCADE")],
        [Index("ix_orders_user", ["user_id"], scans=0)])
    users = Table("users", None, [Column("id", "INT", primary_key=True)], ["id"])
    s = Schema([t, users], dialect="postgresql")
    short, full = to_context(analyze(s)), to_context(analyze(s), ContextOptions(full=True))
    assert "on-delete-cascade" not in short and "ix_orders_user" not in short
    assert '→users.id on-delete-cascade =0 "buyer"' in full
    assert "(user_id) [ix_orders_user, 0 scans]" in full


def test_views_say_what_they_read():
    s = shop()
    s.views = [View("big_orders", None, columns=[Column("id", "INT")], depends_on=["orders", "users"],
                    definition="SELECT id FROM orders"),
               View("daily", None, materialized=True, depends_on=["big_orders"], row_count=10)]
    s.views_included = True
    text = to_context(analyze(s))
    assert "- big_orders reads orders, users: id" in text
    assert "- daily (materialized) (~10 rows) reads big_orders" in text
    assert "SELECT" not in text
    assert "sql: SELECT id FROM orders" in to_context(analyze(s), ContextOptions(full=True))


def test_findings_are_grouped_by_rule_with_ids_and_sql():
    r = analyze(shop())
    text = to_context(r)
    findings = text.split("## Findings")[1]
    assert "### fk-without-index · " in findings
    fk_ids = [f.id for f in r.findings if f.rule == "fk-without-index"]
    for i in fk_ids:
        assert re.search(rf'CREATE INDEX .*;  -- {i}', findings)
    assert findings.count("Joins along the foreign key") == 1


def test_info_findings_have_no_explanation_or_sql(demo_report):
    text = to_context(demo_report)
    block = text.split("### hub-table")[1].split("###")[0]
    assert "Many tables depend" not in block and "```" not in block
    assert "products: 8 relationships" in block


# ---------------------------------------------------------------- caveats


def test_caveats_without_statistics(demo_report):
    text = to_context(demo_report).split("## Tables")[0]
    assert "No usage statistics" in text and "Don't conclude" in text
    assert "Row counts are exact" in text
    assert "Not checked: unused-index, unread-table, unread-materialized-view." in text
    assert "Checked, nothing found: empty-table, matview-without-unique-index, wide-table." in text
    assert "doesn't see queries" in text


def test_caveats_with_young_statistics_ignores_and_notes():
    s = shop()
    for t in s.tables:
        t.reads, t.activity = 1, 1
    s.stats_days, s.notes = 2.5, ["no permission to read index sizes"]
    r = analyze(s, ignore=[Ignore("no-primary-key", ["logs"], "append-only log", "dbsight.toml")])
    text = to_context(r, ContextOptions(exclude=("tmp_*",))).split("## Tables")[0]
    assert "cover the last 2.5 days" in text
    assert "Row counts are estimates" in text
    assert "usage statistics cover only 2.5 days (need 7" in text
    assert "Introspection: no permission to read index sizes" in text
    assert "Excluded by name: tmp_*." in text
    assert "1 no-primary-key (append-only log)" in text and "Don't suggest these again" in text


# ---------------------------------------------------------------- focus


def _shown(text):
    return set(re.findall(r"^- (\w+)", text.split("## Tables")[1].split("## Findings")[0], re.M))


def test_focus_depth_zero_is_just_the_table():
    text = to_context(analyze(shop()), ContextOptions(focus=("orders",), depth=0))
    assert _shown(text) == {"orders"}
    assert "Partial view: 1 of 5 tables and views (focus orders, depth 0)" in text
    assert "Not shown: users, order_items, products, logs." in text


def test_focus_follows_relations_both_ways():
    text = to_context(analyze(shop()), ContextOptions(focus=("orders",), depth=1))
    assert _shown(text) == {"orders", "users", "order_items"}
    text = to_context(analyze(shop()), ContextOptions(focus=("orders",), depth=2))
    assert _shown(text) == {"orders", "users", "order_items", "products"}


def test_focus_globs_and_views_reading_the_focused_tables():
    s = shop()
    s.views = [View("v_orders", None, depends_on=["orders"]), View("v_top", None, depends_on=["v_orders"]),
               View("v_logs", None, depends_on=["logs"])]
    s.views_included = True
    text = to_context(analyze(s), ContextOptions(focus=("order*",), depth=0))
    assert _shown(text) == {"orders", "order_items", "v_orders", "v_top"}


def test_focus_keeps_findings_of_shown_tables_and_counts_the_rest():
    r = analyze(shop())
    text = to_context(r, ContextOptions(focus=("orders",), depth=0))
    shown = [f for f in r.findings if "orders" in f.tables]
    assert all(f.id in text for f in shown)
    hidden = [f for f in r.findings if "orders" not in f.tables]
    assert hidden and not any(f.id in text for f in hidden)
    assert f"{len(hidden)} findings on objects not shown" in text


# ---------------------------------------------------------------- budget


def test_max_tokens_drops_detail_before_tables(demo_report):
    full = to_context(demo_report)
    text = to_context(demo_report, ContextOptions(max_tokens=estimate_tokens(full) - 200))
    assert "SQL fixes left out" in text and "```sql" not in text
    assert "column types left out" not in text  # one step was enough
    assert all(f.id in text for f in demo_report.findings)  # ids stay
    tiny = to_context(demo_report, ContextOptions(max_tokens=100))
    assert "columns and indexes left out for 26 of 26 tables" in tiny and "still ~" in tiny
    assert all(re.search(rf"^- {t.name}\b", tiny, re.M) for t in demo_report.schema.tables)


def test_columns_go_table_by_table_least_used_first(demo_report):
    no_types = to_context(demo_report, ContextOptions(max_tokens=estimate_tokens(to_context(demo_report)) // 2))
    m = re.search(r"columns and indexes left out for (\d+) of 26 tables", no_types)
    assert m and 0 < int(m.group(1)) < 26
    assert estimate_tokens(no_types) <= estimate_tokens(to_context(demo_report)) // 2
    lines = {x.split()[1]: x for x in no_types.splitlines() if x.startswith("- ")}
    assert ":" in lines["order_items"]  # has findings: keeps its columns longest
    assert lines["suppliers"].startswith("- suppliers (") and ":" not in lines["suppliers"]


def test_no_budget_means_no_shortening(demo_report):
    assert "Shortened" not in to_context(demo_report, ContextOptions(max_tokens=10**6))


# ---------------------------------------------------------------- helpers


def test_compact_numbers_and_short_types():
    assert [compact(n) for n in (999, 1000, 12_345, 1_234_567, 3_000_000_000)] == ["999", "1k", "12k", "1.2M", "3B"]
    assert short_type("CHARACTER VARYING(255)") == "varchar(255)"
    assert short_type("timestamp without time zone") == "timestamp"
    assert short_type("NUMERIC(10, 2)") == "numeric(10,2)"


# ---------------------------------------------------------------- CLI and config


def test_cli_writes_context_and_never_the_path_or_url(demo_db, capsys, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://alice:s3cret@db.example.com/prod")
    assert main(["context", str(demo_db), "--no-config"]) == 0
    out, err = capsys.readouterr()
    assert out.startswith("# Database context: shop.db (sqlite)")
    assert str(demo_db.parent) not in out and "s3cret" not in out and "example.com" not in out
    assert "live database read on" in out
    assert re.search(r"context: ~[\d,]+ tokens", err)


def test_cli_reads_snapshots_and_honors_exclude_and_focus(demo_db, tmp_path, capsys):
    snap = tmp_path / "schema.json"
    main(["export", str(demo_db), "-f", "schema", "-o", str(snap), "--no-config"])
    capsys.readouterr()
    assert main(["context", str(snap), "-x", "legacy_*", "--focus", "orders", "--no-config"]) == 0
    out = capsys.readouterr().out
    assert "from a snapshot file (schema.json)" in out
    assert "legacy_newsletter_2019" not in out and "Excluded by name: legacy_*." in out
    assert "Partial view:" in out


def test_cli_unknown_focus_is_an_error(demo_db):
    with pytest.raises(SystemExit, match="no table or view matches"):
        main(["context", str(demo_db), "--focus", "nope", "--no-config"])


def test_context_section_in_config(demo_db, isolated_cwd, capsys):
    (isolated_cwd / "dbsight.toml").write_text("[context]\nmax-tokens = 500\nfull = true\ndepth = 0\n")
    cfg = load_config(isolated_cwd / "dbsight.toml")
    assert (cfg.context_max_tokens, cfg.context_full, cfg.context_depth) == (500, True, 0)
    main(["context", str(demo_db)])
    assert "Shortened to fit --max-tokens 500" in capsys.readouterr().out
    main(["context", str(demo_db), "--max-tokens", "0"])  # the command line wins; 0 = no limit
    assert "Shortened" not in capsys.readouterr().out


@pytest.mark.parametrize("body, msg", [
    ("[context]\ndepth = -1", "must be 0 or more"),
    ("[context]\nfull = 1", "expected true or false"),
    ("[context]\nmax-token = 5", "did you mean max-tokens"),
])
def test_context_config_is_validated(isolated_cwd, body, msg):
    (isolated_cwd / "dbsight.toml").write_text(body)
    with pytest.raises(ConfigError, match=msg):
        load_config(isolated_cwd / "dbsight.toml")
