import json
import re

import pytest
from test_analysis import tbl

from dbsight.analysis import Ignore, Thresholds, analyze
from dbsight.cli import main
from dbsight.config import ConfigError, find_config, init_text, load_config, resolve_config
from dbsight.diff import diff
from dbsight.model import ForeignKey, Index, Schema
from dbsight.render import html_payload, to_diff_markdown, to_diff_text, to_markdown, to_text


@pytest.fixture(autouse=True)
def isolated_cwd(tmp_path, monkeypatch):
    """Never pick up a dbsight.toml from the machine running the tests."""
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    return tmp_path / "work"


def write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


def rules(report, rule):
    return [f for f in report.findings if f.rule == rule]


# ------------------------------------------------------------------ finding the file


def test_find_config_walks_up(tmp_path, isolated_cwd):
    deep = isolated_cwd / "a" / "b"
    deep.mkdir(parents=True)
    cfg = write(isolated_cwd / "dbsight.toml", "")
    assert find_config(deep) == (cfg.resolve(), [])


def test_pyproject_needs_the_section(isolated_cwd):
    write(isolated_cwd / "pyproject.toml", "[project]\nname = 'x'\n")
    assert find_config(isolated_cwd)[0] is None or find_config(isolated_cwd)[0].parent != isolated_cwd
    write(isolated_cwd / "pyproject.toml", "[tool.dbsight]\nfail-on = 'high'\n")
    path, _ = find_config(isolated_cwd)
    assert path.name == "pyproject.toml"
    assert load_config(path).fail_on == "high"


def test_dbsight_toml_wins_over_pyproject_with_a_warning(isolated_cwd):
    write(isolated_cwd / "pyproject.toml", "[tool.dbsight]\nfail-on = 'high'\n")
    write(isolated_cwd / "dbsight.toml", "fail-on = 'low'\n")
    cfg = resolve_config()
    assert cfg.path.name == "dbsight.toml" and cfg.fail_on == "low"
    assert "also has a [tool.dbsight] section" in cfg.warnings[0]


def test_explicit_and_disabled(isolated_cwd):
    write(isolated_cwd / "dbsight.toml", "fail-on = 'low'\n")
    other = write(isolated_cwd / "ci.toml", "fail-on = 'high'\n")
    assert resolve_config(str(other)).fail_on == "high"
    assert resolve_config(disabled=True).path is None
    with pytest.raises(ConfigError, match="no such file"):
        resolve_config("missing.toml")
    pyproject = write(isolated_cwd / "pyproject.toml", "[project]\nname = 'x'\n")
    with pytest.raises(ConfigError, match=r"no \[tool.dbsight\] section"):
        load_config(pyproject)


# ------------------------------------------------------------------ validation


@pytest.mark.parametrize("text, message", [
    ("fail_on = 'high'", r"fail_on: unknown key \(did you mean fail-on\?\)"),
    ("[thresholds]\nwide-table-colums = 50", r"\[thresholds\] wide-table-colums: unknown key \(did you mean wide-table-columns\?\)"),
    ("[thresholds]\nwide-table-columns = '50'", r"expected an integer, got \"50\""),
    ("[thresholds]\nhub-min-degree = true", r"expected an integer, got true"),
    ("[thresholds]\nhub-min-degree = 0", r"must be 1 or more"),
    ("schemas = 'public'", r"schemas: expected a list of strings"),
    ("views = 'no'", r"views: expected true or false"),
    ("fail-on = 'critical'", r"fail-on: expected one of high, medium, low, info"),
    ("[[ignore]]\nrule = 'no-primary-keys'", r"#1 rule: no rule named \"no-primary-keys\" \(did you mean no-primary-key\?\)"),
    ("[[ignore]]\ntables = ['a']", r"#1: missing key: rule"),
    ("[[ignore]]\nrule = 'wide-table'\ntable = ['a']", r"#1 table: unknown key \(did you mean tables\?\)"),
    ("[[ignore]]\nrule = 'wide-table'\ntables = []", r"tables: is empty"),
    ("[[ignore]]\nrule = '*'", r"needs tables"),
    ("ignore = ['wide-table']", r"expected \[\[ignore\]\] tables"),
    ("[diff]\nwith_stats = true", r"\[diff\] with_stats: unknown key \(did you mean with-stats\?\)"),
    ("fail-on = ", r"invalid TOML"),
    ("[[ignore]]\nid = 'F-mpqt2'", r"#1: missing key: reason"),
    ("[[ignore]]\nid = 'F-mpqt2'\nreason = ' '", r"#1: missing key: reason"),
    ("[[ignore]]\nid = 'F-mpqt2'\nrule = 'wide-table'\nreason = 'x'", r"#1 rule: can't go with id/ids"),
    ("[[ignore]]\nids = ['F-mpqt2']\ntables = ['a']\nreason = 'x'", r"#1 tables: can't go with id/ids"),
    ("[[ignore]]\nid = 'F-mpqt2'\nids = ['F-7k2mq']\nreason = 'x'", r"#1: use id or ids, not both"),
    ("[[ignore]]\nid = 'mpqt2'\nreason = 'x'", r"#1 id: \"mpqt2\" is not a finding id"),
    ("[[ignore]]\nids = ['F-mpqt2', 'F-ilou0']\nreason = 'x'", r"#1 ids: \"F-ilou0\" is not a finding id"),
    ("[[ignore]]\nids = []\nreason = 'x'", r"#1 ids: is empty"),
    ("baseline = ''", r"baseline: is empty"),
    ("baseline = 1", r"baseline: expected a string"),
    ("fail-on-stale = 'yes'", r"fail-on-stale: expected true or false"),
])
def test_validation_errors(isolated_cwd, text, message):
    path = write(isolated_cwd / "dbsight.toml", text + "\n")
    with pytest.raises(ConfigError, match=message) as exc:
        load_config(path)
    assert str(exc.value).startswith(str(path))


def test_ignore_ids_and_baseline_path(isolated_cwd):
    (isolated_cwd / "sub").mkdir()
    path = write(isolated_cwd / "sub" / "dbsight.toml", 'baseline = "ci/base.json"\nfail-on-stale = true\n'
                 '[[ignore]]\nid = "f-MPQT2"\nreason = "kept on purpose"\n')
    cfg = load_config(path)
    assert cfg.baseline == isolated_cwd / "sub" / "ci" / "base.json"
    assert cfg.fail_on_stale is True
    assert cfg.ignore == [Ignore(reason="kept on purpose", source="dbsight.toml", ids=["F-mpqt2"])]


def test_full_config(isolated_cwd):
    path = write(isolated_cwd / "dbsight.toml", """
schemas = ["public", "billing"]
exclude = ["tmp_*"]
views = false
stats = false
fail-on = "medium"
[diff]
with-stats = true
[thresholds]
wide-table-columns = 60
min-stats-days = 0
[[ignore]]
rule = "no-primary-key"
tables = ["audit_log"]
reason = "append-only"
[[ignore]]
rule = "inferred-relation"
""")
    cfg = load_config(path)
    assert cfg.schemas == ["public", "billing"] and cfg.exclude == ["tmp_*"]
    assert (cfg.views, cfg.stats, cfg.fail_on, cfg.diff_with_stats) == (False, False, "medium", True)
    assert cfg.thresholds == Thresholds(wide_table_columns=60, min_stats_days=0)
    assert cfg.ignore == [Ignore("no-primary-key", ["audit_log"], "append-only", "dbsight.toml"),
                          Ignore("inferred-relation", None, None, "dbsight.toml")]


def test_init_template_is_valid_and_shows_the_defaults(isolated_cwd):
    path = write(isolated_cwd / "dbsight.toml", init_text())
    cfg = load_config(path)
    assert cfg.thresholds == Thresholds() and cfg.ignore == []
    # uncommenting every line gives a valid config too
    uncommented = "\n".join(re.sub(r"^# ([a-z-]+ = |\[\[ignore\]\])", r"\1", line) for line in init_text().splitlines())
    load_config(write(path, uncommented))


# ------------------------------------------------------------------ thresholds


def test_thresholds_change_the_rules():
    wide = tbl("wide", cols=[f"c{i}" for i in range(30)])
    assert not rules(analyze(Schema(tables=[wide])), "wide-table")
    assert rules(analyze(Schema(tables=[wide]), thresholds=Thresholds(wide_table_columns=20)), "wide-table")

    hub = tbl("hub")
    kids = [tbl(f"k{i}", cols=("id", "hub_id"), fks=[ForeignKey(None, ["hub_id"], "hub", ["id"])],
                indexes=[Index("ix", ["hub_id"])]) for i in range(3)]
    s = Schema(tables=[hub, *kids])
    assert not rules(analyze(s), "hub-table")
    assert [f.table for f in rules(analyze(s, thresholds=Thresholds(hub_min_degree=3)), "hub-table")] == ["hub"]


def test_small_table_rows_threshold():
    s = Schema(tables=[tbl("p"), tbl("c", cols=("id", "p_id"), fks=[ForeignKey(None, ["p_id"], "p", ["id"])], rows=5000)])
    [f] = rules(analyze(s), "fk-without-index")
    assert f.severity == "medium"
    [f] = rules(analyze(s, thresholds=Thresholds(small_table_rows=10_000)), "fk-without-index")
    assert f.severity == "low"


def test_min_stats_days_threshold():
    t = tbl("t", cols=("id", "a"), indexes=[Index("ix_a", ["a"], scans=0)])
    t.reads, t.activity = 100, 100
    s = Schema(tables=[t], dialect="postgresql", stats_days=3)
    assert not rules(analyze(s), "unused-index")
    assert rules(analyze(s, thresholds=Thresholds(min_stats_days=2)), "unused-index")


def test_isolated_cluster_min_tables():
    def chain(prefix, n):
        out = [tbl(f"{prefix}0")]
        out += [tbl(f"{prefix}{i}", cols=("id", "up"), fks=[ForeignKey(None, ["up"], f"{prefix}{i-1}", ["id"])],
                    indexes=[Index("ix", ["up"])]) for i in range(1, n)]
        return out
    s = Schema(tables=chain("a", 5) + chain("b", 2))
    assert len(rules(analyze(s), "isolated-cluster")) == 1
    assert not rules(analyze(s, thresholds=Thresholds(isolated_cluster_min_tables=3)), "isolated-cluster")


# ------------------------------------------------------------------ ignoring


def _qualified(name, schema):
    t = tbl(name, pk=())
    t.schema = schema
    return t


def test_ignore_by_table_glob_and_schema():
    s = Schema(tables=[tbl("audit_log", pk=()), tbl("import_tmp", pk=()), _qualified("events", "billing")])

    def hidden(*ignores):
        r = analyze(s, ignore=list(ignores))
        return {i.finding.table for i in r.ignored if i.finding.rule == "no-primary-key"}, \
            {f.table for f in rules(r, "no-primary-key")}

    assert hidden(Ignore("no-primary-key", ["audit_log"])) == ({"audit_log"}, {"import_tmp", "billing.events"})
    assert hidden(Ignore("no-primary-key", ["*_tmp", "billing.*"]))[0] == {"import_tmp", "billing.events"}
    assert hidden(Ignore("no-primary-key", ["events"]))[0] == {"billing.events"}  # bare name matches too
    assert hidden(Ignore("*", ["audit_log"]))[0] == {"audit_log"}
    assert hidden(Ignore("no-primary-key"))[1] == set()
    # rule = "*" with tables hides every rule on those tables only
    r = analyze(s, ignore=[Ignore("*", ["audit_log"])])
    assert not [f for f in r.findings if f.table == "audit_log"]
    assert {i.finding.rule for i in r.ignored} >= {"no-primary-key", "orphan-table"}


def test_ignored_findings_are_reported_not_lost():
    s = Schema(tables=[tbl("audit_log", pk=()), tbl("import_tmp", pk=())])
    r = analyze(s, ignore=[Ignore("no-primary-key", ["audit_log"], "append-only", "dbsight.toml"), "orphan-table"])
    sources = sorted((i.finding.rule, i.finding.table, i.source) for i in r.ignored)
    assert ("no-primary-key", "audit_log", "dbsight.toml") in sources
    assert ("orphan-table", "import_tmp", "cli") in sources
    assert r.summary()["ignored_findings"] == len(r.ignored)
    d = r.to_dict()
    assert {"rule": "no-primary-key", "table": "audit_log", "reason": "append-only"}.items() <= \
        next(i for i in d["ignored"] if i["rule"] == "no-primary-key").items()
    r.config = "dbsight.toml"
    text = to_text(r, verbose=True)
    assert "Ignored: 3 findings hidden by dbsight.toml and --ignore (2 orphan-table, 1 no-primary-key)" in text
    assert "append-only (dbsight.toml)" in text
    md = to_markdown(r)
    assert "<summary>🙈 Ignored (3): 2 orphan-table, 1 no-primary-key, by dbsight.toml and --ignore</summary>" in md
    assert html_payload(r)["ignored"] and html_payload(r)["meta"]["config"] == "dbsight.toml"


def test_no_ignored_section_when_nothing_is_ignored():
    r = analyze(Schema(tables=[tbl("a", pk=())]))
    assert "Ignored" not in to_text(r) and "Ignored" not in to_markdown(r)
    assert "ignored_findings" not in r.summary()


def test_diff_reports_new_findings_an_ignore_hid():
    old = Schema(tables=[tbl("users")])
    new = Schema(tables=[tbl("users"), tbl("audit_log", pk=())])
    d = diff(old, new, ignore=[Ignore("no-primary-key", ["audit_log"], "by design", "dbsight.toml")],
             config="dbsight.toml")
    assert "no-primary-key" not in {f.rule for f in d.new_findings}
    assert [i.finding.rule for i in d.ignored_findings] == ["no-primary-key"]
    assert d.summary()["ignored_new_findings"] == 1
    assert "Ignored: 1 new finding hidden by dbsight.toml (1 no-primary-key)" in to_diff_text(d)
    assert "🙈 Ignored new findings (1)" in to_diff_markdown(d)


def test_diff_thresholds_apply_to_both_sides():
    cols = [f"c{i}" for i in range(30)]
    old, new = Schema(tables=[tbl("w", cols=cols)]), Schema(tables=[tbl("w", cols=[*cols, "extra"])])
    d = diff(old, new, thresholds=Thresholds(wide_table_columns=10))
    assert not d.new_findings and not d.resolved_findings  # wide on both sides, not "new"


# ------------------------------------------------------------------ command line


def test_cli_uses_the_config(demo_db, isolated_cwd, capsys):
    write(isolated_cwd / "dbsight.toml", """
fail-on = "high"
[[ignore]]
rule = "no-primary-key"
tables = ["audit_log", "import_tmp"]
reason = "by design"
[[ignore]]
rule = "orphan-table"
""")
    assert main(["report", str(demo_db)]) == 0  # the high findings are ignored
    captured = capsys.readouterr()
    assert "config: dbsight.toml" in captured.err
    assert "Ignored: 7 findings hidden by dbsight.toml" in captured.out
    # the command line wins: --fail-on replaces, --ignore adds
    assert main(["report", str(demo_db), "--fail-on", "medium"]) == 1
    capsys.readouterr()
    main(["report", str(demo_db), "--ignore", "hub-table", "-f", "json"])
    data = json.loads(capsys.readouterr().out)
    assert data["config"] == "dbsight.toml"
    assert {"cli", "dbsight.toml"} == {i["source"] for i in data["ignored"]}
    assert main(["report", str(demo_db), "--no-config"]) == 0  # no fail-on without the file
    assert "Ignored" not in capsys.readouterr().out


def test_cli_exclude_adds_to_the_config(demo_db, isolated_cwd, capsys):
    write(isolated_cwd / "dbsight.toml", 'exclude = ["legacy_*"]\n')
    main(["report", str(demo_db), "-x", "import_tmp", "-f", "json"])
    tables = {t["name"] for t in json.loads(capsys.readouterr().out)["schema"]["tables"]}
    assert "legacy_newsletter_2019" not in tables and "import_tmp" not in tables and "orders" in tables


def test_cli_bad_config_exits_with_a_clear_error(demo_db, isolated_cwd):
    write(isolated_cwd / "dbsight.toml", "[thresholds]\nhub-degree = 3\n")
    with pytest.raises(SystemExit, match="did you mean hub-min-degree"):
        main(["report", str(demo_db)])


def test_cli_thresholds(demo_db, isolated_cwd, capsys):
    write(isolated_cwd / "dbsight.toml", "[thresholds]\nwide-table-columns = 5\n")
    main(["report", str(demo_db), "-f", "json"])
    assert any(f["rule"] == "wide-table" for f in json.loads(capsys.readouterr().out)["findings"])


def test_init(isolated_cwd, capsys):
    assert main(["init"]) == 0
    assert (isolated_cwd / "dbsight.toml").read_text() == init_text()
    with pytest.raises(SystemExit, match="already exists"):
        main(["init"])
    assert main(["init", "--force"]) == 0
    assert main(["init", "-o", "other.toml"]) == 0 and (isolated_cwd / "other.toml").exists()


def test_demo_ignores_any_config(isolated_cwd, monkeypatch):
    write(isolated_cwd / "dbsight.toml", "this is not toml = = =\n")
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(isolated_cwd))
    assert main(["demo", "--no-open", "-o", str(isolated_cwd / "demo.html")]) == 0
