import json

import pytest
from test_analysis import tbl

from dbsight.analysis import Ignore, IgnoreError, analyze, assign_ids
from dbsight.baseline import Baseline, BaselineEntry, BaselineError, load_baseline
from dbsight.cli import main
from dbsight.context import ContextOptions, to_context
from dbsight.diff import diff
from dbsight.model import ForeignKey, Schema
from dbsight.render import html_payload, to_json, to_markdown, to_text


@pytest.fixture(autouse=True)
def isolated_cwd(tmp_path, monkeypatch):
    """Never pick up a dbsight.toml from the machine running the tests."""
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    return tmp_path / "work"


def shop(rows=5000, log=True, dialect="sqlite"):
    """users <- orders (FK without index); optionally a log table without a primary key."""
    tables = [
        tbl("users", rows=rows),
        tbl("orders", cols=("id", "user_id"), rows=rows,
            fks=[ForeignKey(None, ["user_id"], "users", ["id"])]),
    ]
    if log:
        tables.append(tbl("event_log", cols=("at",), pk=(), rows=rows))
    return Schema(tables=tables, dialect=dialect)


def baseline_of(schema, **kw) -> Baseline:
    r = analyze(schema, **kw)
    return Baseline([BaselineEntry.from_finding(f) for f in r.findings], "base.json")


def rules(fs):
    return sorted(f.rule for f in fs)


# ------------------------------------------------------------------ the file


def test_file_is_sorted_readable_and_has_no_statistics(tmp_path):
    b = baseline_of(shop())
    text = b.to_json()
    data = json.loads(text)
    assert data["format"] == "dbsight-baseline" and data["version"] == 1
    assert set(data) == {"format", "version", "entries"}  # no date, no URL, no version of dbsight
    keys = [(e["rule"], e["table"], e.get("subject") or "") for e in data["entries"]]
    assert keys == sorted(keys)
    fk = next(e for e in data["entries"] if e["rule"] == "fk-without-index")
    assert set(fk) == {"id", "rule", "severity", "table", "subject"}  # no title/facts: they hold row counts
    # the same findings with other statistics write the same file
    assert baseline_of(shop(rows=7000)).to_json() == text
    path = tmp_path / "b.json"
    path.write_text(text, encoding="utf-8")
    assert load_baseline(path).to_json() == text


@pytest.mark.parametrize("content, message", [
    ("not json", "invalid JSON"),
    ('{"format": "other"}', 'expected "dbsight-baseline"'),
    ('{"format": "dbsight-baseline", "version": 9, "entries": []}', "expected 1"),
    ('{"format": "dbsight-baseline", "version": 1, "entries": [{"rule": "no-primary-kee", "severity": "high"}]}',
     "did you mean no-primary-key"),
    ('{"format": "dbsight-baseline", "version": 1, "entries": [{"rule": "no-primary-key", "severity": "huge"}]}',
     "expected one of high"),
    ('{"format": "dbsight-baseline", "version": 1, "entries": [{"rule": "no-primary-key", "severity": "high", '
     '"colour": 1}]}', "unknown key 'colour'"),
])
def test_load_errors(tmp_path, content, message):
    path = tmp_path / "b.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(BaselineError, match=message):
        load_baseline(path)
    with pytest.raises(BaselineError, match="no such file"):
        load_baseline(tmp_path / "missing.json")


# ------------------------------------------------------------------ matching


def test_accepted_findings_are_listed_not_counted():
    b = baseline_of(shop(log=False))
    r = analyze(shop(), baseline=b)
    assert rules(r.findings) == ["no-primary-key", "orphan-table"]  # only the new table counts
    assert rules(a.finding for a in r.accepted) == ["fk-without-index"]
    assert r.summary()["accepted_findings"] == 1 and r.stale == []
    assert r.baseline == "base.json"


def test_match_is_by_key_not_by_id():
    b = baseline_of(shop())
    for e in b.entries:
        e.id = "F-00000"  # ids may grow when keys clash; keys don't change
    r = analyze(shop(), baseline=b)
    assert r.findings == [] and len(r.accepted) == 3


def test_duplicate_findings_need_one_entry_each():
    from dbsight.analysis import Finding
    twice = [Finding("duplicate-foreign-key", "low", "orders", "t", "d", subject="orders(user_id)")
             for _ in range(2)]
    one = Baseline([BaselineEntry.from_finding(twice[0])])
    matched, left = one.match(twice)
    assert list(matched) == [0] and left == []
    two = Baseline([BaselineEntry.from_finding(f) for f in twice])
    matched, left = two.match(twice)
    assert list(matched) == [0, 1] and left == []
    assert len(two.match(twice[:1])[1]) == 1  # one was fixed: one entry left over


def test_worse_severity_counts_again_better_stays_accepted():
    b = baseline_of(shop(rows=10))  # small tables: fk-without-index is low
    r = analyze(shop(rows=5000), baseline=b)
    worse = [f for f in r.findings if f.rule == "fk-without-index"]
    assert len(worse) == 1 and worse[0].severity == "medium" and worse[0].baseline_severity == "low"
    assert "was low in the baseline" in worse[0].facts
    assert "was low in the baseline" in to_text(r)
    b = baseline_of(shop(rows=5000))
    r = analyze(shop(rows=10), baseline=b)
    assert not [f for f in r.findings if f.rule == "fk-without-index"]
    assert "fk-without-index" in rules(a.finding for a in r.accepted)


# ------------------------------------------------------------------ stale entries


def test_fixed_finding_is_a_stale_entry():
    b = baseline_of(shop())
    r = analyze(shop(log=False), baseline=b)
    stale = [e for e in r.stale if e.checked]
    assert {(e.kind, e.rule, e.table) for e in stale} == {("baseline", "no-primary-key", "event_log"),
                                                         ("baseline", "orphan-table", "event_log")}
    assert all(e.source == "base.json" and e.severity for e in stale)
    assert r.summary()["stale_entries"] == 2


def test_entries_this_run_cannot_check_are_not_stale():
    b = baseline_of(shop())
    # the table is excluded with -x
    r = analyze(shop(log=False), baseline=b, exclude=["event_*"])
    assert r.stale and not any(e.checked for e in r.stale)
    assert "excluded" in r.stale[0].why
    # the table's schema wasn't read
    q = Baseline([BaselineEntry("no-primary-key", "high", "billing.events")])
    r = analyze(shop(), baseline=q)
    assert [e.checked for e in r.stale] == [False] and "schema wasn't read" in r.stale[0].why
    # the rule had nothing to work with (no row counts: empty-table not checked)
    e = BaselineEntry("empty-table", "low", "users")
    r = analyze(shop(rows=None), baseline=Baseline([e]))
    assert [x.checked for x in r.stale] == [False] and "wasn't checked" in r.stale[0].why
    # a finding an ignore hides is still there: its entry isn't stale
    r = analyze(shop(), baseline=b, ignore=["no-primary-key"])
    assert r.stale == [] and rules(i.finding for i in r.ignored) == ["no-primary-key"]


# ------------------------------------------------------------------ ignore by id


def test_ignore_by_id():
    first = analyze(shop())
    fk = next(f for f in first.findings if f.rule == "fk-without-index")
    r = analyze(shop(), ignore=[Ignore(reason="tiny table", source="dbsight.toml", ids=[fk.id])])
    assert [i.finding.id for i in r.ignored] == [fk.id] and r.ignored[0].reason == "tiny table"
    assert fk.id not in {f.id for f in r.findings}
    # ids are the same with or without the ignore
    assert {f.id for f in r.all_findings} == {f.id for f in first.findings}


def test_ignore_id_survives_a_longer_id_and_refuses_an_ambiguous_one():
    r = analyze(shop())
    fk = next(f for f in r.findings if f.rule == "fk-without-index")
    longer = fk.id + "x"
    from dbsight import analysis
    original = analysis.assign_ids

    def lengthen(findings):
        original(findings)
        for f in findings:
            if f.id == fk.id:
                f.id = longer
    analysis.assign_ids = lengthen
    try:
        r = analyze(shop(), ignore=[Ignore(reason="r", ids=[fk.id])])
        assert [i.finding.id for i in r.ignored] == [longer]

        def clash(findings):  # two findings now share the old 5-character prefix
            original(findings)
            fk_finding = next(f for f in findings if f.rule == "fk-without-index")
            other = next(f for f in findings if f.rule != "fk-without-index")
            fk_finding.id, other.id = fk.id + "a", fk.id + "b"
        analysis.assign_ids = clash
        with pytest.raises(IgnoreError, match="now matches"):
            analyze(shop(), ignore=[Ignore(reason="r", ids=[fk.id])])
    finally:
        analysis.assign_ids = original


def test_unknown_ignore_id_is_stale_only_when_every_rule_ran():
    r = analyze(shop(), ignore=[Ignore(reason="old", source="dbsight.toml", ids=["F-zzzzz"])])
    assert [(e.kind, e.id, e.checked) for e in r.stale] == [("ignore", "F-zzzzz", True)]
    # PostgreSQL without usage statistics: the id may name an unused-index finding
    r = analyze(shop(dialect="postgresql"), ignore=[Ignore(reason="old", ids=["F-zzzzz"])])
    assert [e.checked for e in r.stale] == [False] and "unused-index" in r.stale[0].why


def test_assign_ids_is_unchanged_by_the_order_of_ignoring():
    plain = analyze(shop())
    ids = [f.id for f in plain.findings]
    again = list(plain.findings)
    assign_ids(again)
    assert [f.id for f in again] == ids


# ------------------------------------------------------------------ outputs


def test_text_markdown_json_html_and_context_show_accepted_and_stale():
    b = baseline_of(shop(log=False))
    b.entries[0].reason = "legacy"
    b.entries.append(BaselineEntry("no-primary-key", "high", "gone"))
    r = analyze(shop(), baseline=b)
    text = to_text(r, verbose=True)
    assert "Accepted: 1 finding as known debt in base.json (1 fk-without-index)" in text
    assert "Stale: 1 entry matches no finding" in text and "baseline F-" not in text  # entry had no id
    assert "baseline no-primary-key gone" in text and "dbsight baseline --prune" in text
    assert "legacy" in text
    md = to_markdown(r)
    assert "📌 Accepted (1): known debt in base.json" in md and "🧹 Stale (1)" in md
    data = json.loads(to_json(r))
    assert len(data["accepted"]) == 1 and data["accepted"][0]["reason"] == "legacy"
    assert data["stale"][0]["table"] == "gone" and data["baseline"] == "base.json"
    payload = html_payload(r)
    assert payload["meta"]["baseline"] == "base.json" and len(payload["accepted"]) == 1
    ctx = to_context(r, ContextOptions())
    assert "Accepted as known debt in base.json (1 findings" in ctx and "orders(user_id) F-" in ctx
    assert "Reasons given: legacy." in ctx


def test_no_new_findings_message():
    r = analyze(shop(), baseline=baseline_of(shop()))
    assert "No new findings. ✨" in to_text(r) and "No new findings. ✨" in to_markdown(r)


def test_diff_lists_new_findings_the_baseline_accepts():
    old, new = shop(log=False), shop()
    d = diff(old, new, baseline=baseline_of(new))
    assert d.new_findings == [] and rules(a.finding for a in d.accepted_findings) == ["no-primary-key", "orphan-table"]
    assert d.summary()["accepted_new_findings"] == 2
    assert d.to_dict()["baseline"] == "base.json"
    d = diff(old, new)
    assert rules(d.new_findings) == ["no-primary-key", "orphan-table"] and "accepted_new_findings" not in d.summary()


# ------------------------------------------------------------------ command line


def write_db(path, log=True, rows=50):
    import sqlite3
    c = sqlite3.connect(path)
    c.executescript("DROP TABLE IF EXISTS event_log; DROP TABLE IF EXISTS orders; DROP TABLE IF EXISTS users;"
                    "CREATE TABLE users(id INTEGER PRIMARY KEY);"
                    "CREATE TABLE orders(id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(id));"
                    + ("CREATE TABLE event_log(at TEXT);" if log else ""))
    c.executemany("INSERT INTO users(id) VALUES (?)", [(i,) for i in range(rows)])
    c.commit()
    c.close()
    return str(path)


def test_cli_baseline_update_keeps_reasons_and_prunes(isolated_cwd, capsys):
    db = write_db(isolated_cwd / "app.db")
    assert main(["baseline", db]) == 0
    path = isolated_cwd / "dbsight-baseline.json"
    first = path.read_text(encoding="utf-8")
    assert "wrote dbsight-baseline.json: 4 entries, 4 added, 0 kept" in capsys.readouterr().err
    assert main(["baseline", db]) == 0
    assert path.read_text(encoding="utf-8") == first  # same findings, same bytes
    data = json.loads(first)
    for e in data["entries"]:
        e["reason"] = "known"
    path.write_text(json.dumps(data), encoding="utf-8")
    write_db(isolated_cwd / "app.db", log=False)
    assert main(["baseline", db]) == 0
    err = capsys.readouterr().err
    assert "2 stale entries kept" in err and "--prune" in err
    kept = json.loads(path.read_text(encoding="utf-8"))["entries"]
    assert len(kept) == 4 and all(e["reason"] == "known" for e in kept)
    assert main(["baseline", db, "--prune"]) == 0
    assert "2 stale removed" in capsys.readouterr().err
    assert len(json.loads(path.read_text(encoding="utf-8"))["entries"]) == 2


def test_cli_report_fail_on_counts_only_new_findings(isolated_cwd, capsys):
    db = write_db(isolated_cwd / "app.db")
    assert main(["report", db, "--fail-on", "high"]) == 1
    assert main(["baseline", db]) == 0
    assert main(["report", db, "--baseline", "dbsight-baseline.json", "--fail-on", "high"]) == 0
    # a migration adds a table without a primary key: the report fails again
    import sqlite3
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE junk(a TEXT)")
    c.commit()
    c.close()
    capsys.readouterr()
    assert main(["report", db, "--baseline", "dbsight-baseline.json", "--fail-on", "high"]) == 1
    out = capsys.readouterr().out
    assert "junk" in out and "Accepted: 4 findings" in out


def test_cli_fail_on_stale_and_config(isolated_cwd, capsys):
    db = write_db(isolated_cwd / "app.db")
    (isolated_cwd / "conf").mkdir()
    (isolated_cwd / "conf" / "dbsight.toml").write_text('baseline = "base.json"\n', encoding="utf-8")
    cfg = ["--config", "conf/dbsight.toml"]
    with pytest.raises(SystemExit, match="no such file.*dbsight baseline"):
        main(["report", db, *cfg])
    assert main(["baseline", db, *cfg]) == 0
    assert (isolated_cwd / "conf" / "base.json").is_file()  # relative to the config file
    write_db(isolated_cwd / "app.db", log=False)
    assert main(["report", db, *cfg]) == 0
    assert main(["report", db, *cfg, "--fail-on-stale"]) == 1
    assert "--fail-on-stale" in capsys.readouterr().err
    (isolated_cwd / "conf" / "dbsight.toml").write_text('baseline = "base.json"\nfail-on-stale = true\n',
                                                        encoding="utf-8")
    assert main(["report", db, *cfg]) == 1
    assert main(["report", db, *cfg, "--no-baseline"]) == 0  # no baseline, nothing stale


def test_cli_ignore_id_from_config(isolated_cwd, capsys):
    db = write_db(isolated_cwd / "app.db")
    assert main(["report", db, "-f", "json", "--no-config"]) == 0
    fid = next(f["id"] for f in json.loads(capsys.readouterr().out)["findings"] if f["rule"] == "no-primary-key")
    (isolated_cwd / "dbsight.toml").write_text(
        f'[[ignore]]\nid = "{fid.upper()}"\nreason = "append-only log"\n'
        '[[ignore]]\nids = ["F-zzzzz"]\nreason = "gone"\n', encoding="utf-8")
    assert main(["report", db, "-v"]) == 0
    out = capsys.readouterr().out
    assert "no-primary-key" not in out.split("Ignored:")[0]
    assert "append-only log" in out and "[[ignore]] id F-zzzzz (gone)" in out
    assert main(["html", db, "-o", "x.html"]) == 0
    assert "stale" in capsys.readouterr().err


def test_cli_diff_and_context_take_the_baseline(isolated_cwd, capsys):
    old = write_db(isolated_cwd / "old.db", log=False)
    new = write_db(isolated_cwd / "new.db")
    assert main(["baseline", new]) == 0
    assert main(["diff", old, new, "--fail-on", "high"]) == 1
    assert main(["diff", old, new, "--baseline", "dbsight-baseline.json", "--fail-on", "high"]) == 0
    capsys.readouterr()
    assert main(["diff", old, new, "--baseline", "dbsight-baseline.json", "-f", "markdown"]) == 0
    assert "📌 Accepted new findings (2)" in capsys.readouterr().out
    assert main(["context", new, "--baseline", "dbsight-baseline.json"]) == 0
    assert "Accepted as known debt in dbsight-baseline.json (4 findings" in capsys.readouterr().out
