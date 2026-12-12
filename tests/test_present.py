"""Report layout: folding, grouping, "start here", --explain, --min-severity, [report]."""

import json
import re

import pytest
from test_analysis import tbl

from dbsight.analysis import RULE_DOCS, RULE_NAMES, Finding, analyze, is_destructive
from dbsight.cli import main
from dbsight.config import ConfigError, load_config
from dbsight.diff import diff
from dbsight.model import ForeignKey, Schema
from dbsight.present import ReportOptions, group, parse_explain, sql_script, top_actions, visible
from dbsight.render import to_diff_markdown, to_diff_text, to_json, to_markdown, to_text

ANSI = re.compile(r"\033\[[0-9;]*m")


@pytest.fixture(autouse=True)
def isolated_cwd(tmp_path, monkeypatch):
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    return tmp_path / "work"


def fk(col, target):
    return ForeignKey(None, [col], target, ["id"])


def big_schema(n=6):
    """``n`` tables with an unindexed FK each (medium), plus small ones (low)."""
    tables = [tbl("users", rows=50_000)]
    for i in range(n):
        tables.append(tbl(f"big{i}", ("id", "user_id"), fks=[fk("user_id", "users")], rows=10_000 + i))
    tables += [tbl("small0", ("id", "user_id"), fks=[fk("user_id", "users")], rows=10),
               tbl("small1", ("id", "user_id"), fks=[fk("user_id", "users")], rows=20)]
    tables += [tbl("nopk_a", ("x",), pk=(), rows=5), tbl("nopk_b", ("x",), pk=(), rows=500_000)]
    return Schema(tables, dialect="postgresql")


@pytest.fixture
def report():
    return analyze(big_schema())


# ------------------------------------------------------------------ rule texts


def test_every_rule_has_a_generic_text():
    assert sorted(RULE_DOCS) == RULE_NAMES
    for doc in RULE_DOCS.values():
        assert doc.summary[0].isupper() and doc.why.endswith(".")
        assert "`" not in doc.why  # generic: never names a table


def test_findings_carry_a_short_subject_and_their_own_facts(demo_report):
    f = next(f for f in demo_report.findings if f.title == "Foreign key `order_items(product_id)` has no index")
    assert f.subject == "order_items(product_id)" and f.label == f.subject
    assert f.facts == "references `products`, ~14,000 rows"
    hub = next(f for f in demo_report.findings if f.rule == "hub-table")
    assert hub.subject is None and hub.label == "products"


# ------------------------------------------------------------------ folding


def test_a_rule_firing_twice_or_more_is_folded(report):
    groups = group(report.findings, ReportOptions())
    medium = next(g for g in groups if g.key == "medium")
    assert [(b.rule, len(b.findings), b.folded) for b in medium.blocks] == [
        ("fk-without-index", 6, True), ("orphan-table", 2, True)]
    assert all(not b.folded for g in group(report.findings, ReportOptions(fold=False)) for b in g.blocks)


def test_a_single_finding_keeps_the_old_layout():
    r = analyze(Schema([tbl("users"), tbl("a", ("x",), pk=())], dialect="postgresql"))
    text = to_text(r, verbose=True)
    assert "HIGH   a has no primary key  no-primary-key" in text
    assert "Without a primary key rows can't be uniquely identified" in text
    assert "Tables without a primary key" not in text


def test_plain_text_packs_the_folded_list_on_few_lines(report):
    text = to_text(report, opts=ReportOptions(top=0))
    assert "MEDIUM Foreign keys without an index (6)  fk-without-index" in text
    assert "         big0(user_id), big1(user_id), big2(user_id)," in text
    assert text.count("\n") < len(report.findings) + 8
    assert "Joins along the foreign key" not in text  # explanations only with -v / --explain


def test_verbose_explains_once_and_gives_one_script(report):
    text = to_text(report, verbose=True, opts=ReportOptions(top=0))
    why = RULE_DOCS["fk-without-index"].why
    assert text.count(why) == 1  # medium and low blocks of the same rule: said once
    # every finding has a fix: the script is the list, each fix ends with its facts
    assert re.search(r'CREATE INDEX "ix_big0_user_id" ON "big0" \("user_id"\);  -- F-[0-9a-z]{5}: '
                     r'references users, ~10,000 rows', text)
    assert "- big0(user_id)" not in text
    script = text.split(why)[1].split("\n\n")[0]
    assert script.count("CREATE INDEX") == 6
    isolated = text.split("Isolated tables (2)")[1]  # no SQL fix: a list of items
    assert re.search(r"- nopk_a \(F-[0-9a-z]{5}\): ~5 rows", isolated)


def test_no_fold_is_the_old_format(report):
    text = to_text(report, verbose=True, opts=ReportOptions(fold=False, top=0))
    assert text.count("Joins from users to") == 8
    assert "Foreign keys without an index" not in text


def test_nothing_is_lost_in_any_layout(demo_report, report):
    for r in (demo_report, report):
        for opts in (ReportOptions(), ReportOptions(group_by="rule"), ReportOptions(group_by="table"),
                     ReportOptions(fold=False), ReportOptions(group_by="rule", explain=("all",))):
            text, md = to_text(r, opts=opts), to_markdown(r, opts)
            for f in r.findings:
                fix = f.suggestion.splitlines()[-1] if f.suggestion else "\0"
                assert f.label in text or f.title.replace("`", "") in text or fix in text, (opts, f)
                assert f"`{f.label}`" in md or f.title in md or fix in md, (opts, f)
                if f.suggestion:
                    assert f.suggestion.splitlines()[-1] in md


def test_sql_script_says_a_shared_comment_once():
    fs = [Finding("r", "low", t, "t", "d", f"-- after checking:\nDROP TABLE {t};") for t in "ab"]
    assert sql_script(fs) == "-- after checking:\nDROP TABLE a;\nDROP TABLE b;"
    mixed = fs + [Finding("r", "low", "c", "t", "d", "DROP TABLE c;")]
    assert sql_script(mixed).count("-- after checking:") == 2
    assert sql_script([Finding("r", "low", "a", "t", "d")]) is None


# ------------------------------------------------------------------ group by


def test_group_by_rule_puts_every_severity_of_a_rule_together(report):
    text = to_text(report, opts=ReportOptions(group_by="rule", top=0))
    assert "Foreign keys without an index (8: 6 medium · 2 low)  fk-without-index" in text
    assert "    LOW    small0(user_id), small1(user_id)" in text
    md = to_markdown(report, ReportOptions(group_by="rule", top=0))
    assert "## Foreign keys without an index · `fk-without-index` (8)" in md
    assert re.search(r"- 🟡 `small0\(user_id\)` \(F-[0-9a-z]{5}\): references `users`, ~10 rows", md)


def test_group_by_table_explains_rules_at_the_end(demo_report):
    opts = ReportOptions(group_by="table", top=0, explain=("fk-without-index",))
    text = to_text(demo_report, opts=opts)
    assert "  order_items (2)\n    MEDIUM Foreign key order_items(product_id) has no index" in text
    assert text.index("  (several tables) (2)") > text.index("  wishlists (")  # schema-wide last
    about = text.split("About the rules")[1]
    assert "fk-without-index:" in about and "no-primary-key" not in about
    md = to_markdown(demo_report, ReportOptions(group_by="table"))
    assert "## `order_items` (2)" in md and "## Several tables (2)" in md
    assert "- **Foreign keys without an index** (`fk-without-index`):" in md


# ------------------------------------------------------------------ start here


def test_top_actions_rank_severity_then_fix_then_size(report):
    top = top_actions(report, report.findings, 5)
    # nopk_* are also isolated (medium, no SQL fix): fixes first, then the biggest table
    assert [f.label for f in top] == ["nopk_b", "nopk_a", "big5(user_id)", "big4(user_id)", "nopk_b"]


def test_top_actions_leave_out_drops_and_info(demo_report):
    top = top_actions(demo_report, demo_report.findings, 10)
    assert top and not any(is_destructive(f) or f.severity == "info" for f in top)
    assert all(sum(x.rule == f.rule for x in top) <= 2 for f in top)


def test_top_actions_only_when_the_report_is_long(report):
    assert top_actions(report, report.findings, 0) == []
    assert top_actions(report, report.findings[:5], 5) == []
    assert "Start here" not in to_text(report, opts=ReportOptions(top=0))
    assert "Start here (suggested: worst first" in to_text(report)
    assert "## 👉 Start here" in to_markdown(report)


# ------------------------------------------------------------------ explain / min-severity


def test_explain_only_some_rules(demo_report):
    text = to_text(demo_report, opts=ReportOptions(explain=("fk-without-index",), top=0))
    assert RULE_DOCS["fk-without-index"].why in text
    assert 'CREATE INDEX "ix_carts_user_id"' in text
    assert "ADD PRIMARY KEY" not in text


def test_parse_explain():
    assert parse_explain(["fk-without-index,no-primary-key", "all", "fk-without-index"]) == (
        "fk-without-index", "no-primary-key", "all")
    with pytest.raises(ValueError, match="nope"):
        parse_explain(["nope"])


def test_min_severity_hides_but_counts(demo_report):
    shown, hidden = visible(demo_report.findings, "medium")
    assert {f.severity for f in shown} == {"high", "medium"} and len(hidden) == 7
    text = to_text(demo_report, opts=ReportOptions(min_severity="medium"))
    assert "Findings: 4 high  8 medium  5 low  2 info" in text  # totals untouched
    assert "Hidden: 5 low · 2 info below min-severity medium" in text
    assert "LOW " not in text.split("Hidden")[1]
    assert "> Hidden: 5 low · 2 info below min-severity medium." in to_markdown(demo_report, ReportOptions(min_severity="medium"))


def test_min_severity_can_hide_everything():
    r = analyze(Schema([tbl("users"), tbl("a")], dialect="postgresql"))  # two isolated tables: medium
    text = to_text(r, opts=ReportOptions(min_severity="high"))
    assert "Hidden: 2 medium below min-severity high" in text and "No findings at or above high." in text
    assert "No findings at or above high." in to_markdown(r, ReportOptions(min_severity="high"))


# ------------------------------------------------------------------ JSON and diff


def test_json_holds_everything_plus_rule_texts(report):
    data = json.loads(to_json(report))
    assert len(data["findings"]) == len(report.findings)
    assert data["rules"]["fk-without-index"]["summary"] == "Foreign keys without an index"
    assert set(data["rules"]) == {f.rule for f in report.findings}
    assert {"subject", "facts"} <= set(data["findings"][0])


def test_diff_folds_new_and_resolved_findings():
    old = Schema([tbl("users")], dialect="postgresql")
    new = big_schema(4)
    d = diff(old, new)
    text = to_diff_text(d)
    # diff strips row counts by default, so the small tables are medium too
    assert "    MEDIUM Foreign keys without an index (6)  fk-without-index" in text
    md = to_diff_markdown(d)
    assert "<details><summary>🟠 Foreign keys without an index (6) · <code>fk-without-index</code></summary>" in md
    assert md.count(RULE_DOCS["orphan-table"].why) == 1
    assert md.count("<details>") == md.count("</details>")
    back = to_diff_markdown(diff(new, old))
    assert "- ✅ Foreign keys without an index (6) · `fk-without-index`: `big0(user_id)`" in back
    hidden = to_diff_text(d, opts=ReportOptions(min_severity="high"))
    assert "Hidden: 8 medium below min-severity high" in hidden
    assert "fk-without-index" not in hidden.split("Hidden")[1]
    assert "Foreign key <code>big0(user_id)</code> has no index" in to_diff_markdown(d, ReportOptions(fold=False))


# ------------------------------------------------------------------ config and CLI


def test_report_section(isolated_cwd):
    path = isolated_cwd / "dbsight.toml"
    path.write_text('[report]\ngroup-by = "rule"\ntop = 0\nexplain = ["fk-without-index"]\n'
                    'min-severity = "low"\nfold = false\n')
    cfg = load_config(path)
    assert (cfg.group_by, cfg.top, cfg.explain, cfg.min_severity, cfg.fold) == (
        "rule", 0, ["fk-without-index"], "low", False)


@pytest.mark.parametrize("text, message", [
    ("group-by = 'tables'", r"\[report\] group-by: expected one of severity, rule, table"),
    ("top = -1", r"\[report\] top: must be 0 or more"),
    ("top = '5'", r"expected an integer"),
    ("explain = ['fk-without-indexes']", r"no rule named \"fk-without-indexes\" \(did you mean fk-without-index\?\)"),
    ("explain = 'all'", r"expected a list of strings"),
    ("min-severity = 'critical'", r"min-severity: expected one of high, medium, low, info"),
    ("fold = 'yes'", r"fold: expected true or false"),
    ("group_by = 'rule'", r"group_by: unknown key \(did you mean group-by\?\)"),
])
def test_report_section_validation(isolated_cwd, text, message):
    path = isolated_cwd / "dbsight.toml"
    path.write_text(f"[report]\n{text}\n")
    with pytest.raises(ConfigError, match=message):
        load_config(path)


def test_cli_layout_options(demo_db, capsys):
    main(["report", str(demo_db), "--group-by", "rule", "--top", "0", "--explain", "orphan-table"])
    out = capsys.readouterr().out
    assert "Isolated tables (5: 2 high · 2 medium · 1 low)  orphan-table" in out
    assert "Start here" not in out and RULE_DOCS["orphan-table"].why in out
    main(["report", str(demo_db), "--no-fold"])
    assert "Tables without a primary key" not in capsys.readouterr().out
    with pytest.raises(SystemExit, match="--explain: no rule named nope"):
        main(["report", str(demo_db), "--explain", "nope"])
    with pytest.raises(SystemExit):
        main(["report", str(demo_db), "--top", "-1"])


def test_cli_min_severity_never_changes_the_exit_code(demo_db, capsys):
    assert main(["report", str(demo_db), "--min-severity", "high", "--fail-on", "low"]) == 1
    assert "Hidden: 8 medium · 5 low · 2 info" in capsys.readouterr().out


def test_cli_uses_the_report_section_and_the_command_line_wins(demo_db, isolated_cwd, capsys):
    (isolated_cwd / "dbsight.toml").write_text('[report]\ngroup-by = "table"\nfold = false\ntop = 0\n'
                                               'explain = ["all"]\n')
    main(["report", str(demo_db)])
    out = capsys.readouterr().out
    assert "  order_items (2)" in out and "About the rules" in out
    main(["report", str(demo_db), "--group-by", "severity", "--fold", "--explain", "hub-table"])
    out = capsys.readouterr().out
    assert "Foreign keys without an index (3)" in out and "About the rules" not in out
    assert "ADD PRIMARY KEY" not in out  # --explain replaced the file's list
    main(["report", str(demo_db), "-f", "json"])
    assert len(json.loads(capsys.readouterr().out)["findings"]) == 19  # JSON ignores the layout


def test_cli_diff_layout_options(demo_db, tmp_path, capsys):
    snap = tmp_path / "old.json"
    main(["export", str(demo_db), "-f", "schema", "-o", str(snap), "--no-config"])
    assert main(["diff", str(snap), str(demo_db), "--no-fold", "--min-severity", "high",
                 "--explain", "all", "--no-config"]) == 0
    with pytest.raises(SystemExit):
        main(["diff", str(snap), str(demo_db), "--group-by", "rule"])  # report only


def test_html_groups_the_issues_sidebar(demo_report):
    from dbsight.render import html_payload, to_html
    payload = html_payload(demo_report)
    assert payload["rules"]["fk-without-index"]["summary"] == "Foreign keys without an index"
    assert all("subject" in f and "facts" in f for f in payload["findings"])
    html = to_html(demo_report)
    for mode in ("severity", "rule", "table"):
        assert f'data-g="{mode}"' in html
    assert "Several tables" in html and 'class="hl"' in html
