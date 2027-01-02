import json

import pytest

from dbsight.analysis import analyze
from dbsight.cli import main
from dbsight.model import Column, Schema, Table, View
from dbsight.render import to_html, to_mermaid


def test_html_command(demo_db, tmp_path):
    out = tmp_path / "graph.html"
    assert main(["html", str(demo_db), "-o", str(out)]) == 0
    html = out.read_text(encoding="utf-8")
    assert html.startswith("<!DOCTYPE html>")
    assert "__DATA__" not in html and "__VENDOR__" not in html
    data = html.split('<script id="dbsight-data" type="application/json">')[1].split("</script>")[0]
    payload = json.loads(data)
    assert payload["summary"]["tables"] == 26


def test_report_fail_on(demo_db, capsys):
    assert main(["report", str(demo_db), "--fail-on", "high"]) == 1
    assert main(["report", str(demo_db), "--ignore", "no-primary-key", "--ignore", "orphan-table",
                 "--fail-on", "high"]) == 0
    assert "fk-without-index" in capsys.readouterr().out


def test_report_formats(demo_db, capsys):
    main(["report", str(demo_db), "-f", "json"])
    assert json.loads(capsys.readouterr().out)["format"] == "dbsight-report"
    main(["report", str(demo_db), "-f", "markdown"])
    assert capsys.readouterr().out.startswith("# dbsight report")


def test_export_and_snapshot_roundtrip(demo_db, tmp_path, capsys):
    snap = tmp_path / "schema.json"
    main(["export", str(demo_db), "-f", "schema", "-o", str(snap)])
    # a snapshot can be analyzed without the database
    main(["report", str(snap), "-f", "json"])
    assert json.loads(capsys.readouterr().out)["summary"]["tables"] == 26
    main(["export", str(snap), "-f", "mermaid"])
    assert capsys.readouterr().out.startswith("erDiagram")
    main(["export", str(snap), "-f", "dot"])
    assert capsys.readouterr().out.startswith("digraph dbsight")


def test_exclude(demo_db, capsys):
    main(["report", str(demo_db), "-f", "json", "-x", "legacy_*", "-x", "import_tmp"])
    assert json.loads(capsys.readouterr().out)["summary"]["tables"] == 24


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("command,fmt", [("report", "json"), ("export", "schema")])
def test_exclude_filters_snapshot_tables_and_views(tmp_path, capsys, wrapped, command, fmt):
    schema = Schema(
        tables=[Table(name="keep"), Table(name="tmp_table")],
        views=[View(name="keep_view"), View(name="tmp_view")],
        views_included=True,
    ).to_dict()
    snap = tmp_path / "snapshot.json"
    snap.write_text(json.dumps({"format": "dbsight-report", "schema": schema} if wrapped else schema))
    assert main([command, str(snap), "-f", fmt, "-x", "tmp_*"]) == 0
    result = json.loads(capsys.readouterr().out)
    selected = result["schema"] if command == "report" else result
    assert [table["name"] for table in selected["tables"]] == ["keep"]
    assert [view["name"] for view in selected["views"]] == ["keep_view"]


def test_missing_source():
    with pytest.raises(SystemExit):
        main(["report", "does-not-exist.db"])


def test_html_escapes_hostile_names():
    evil = "</script><script>alert(1)</script>"
    schema = Schema(tables=[Table(name=evil, columns=[Column("id", "INT", primary_key=True)], primary_key=["id"])])
    html = to_html(analyze(schema))
    assert evil not in html


def test_mermaid_sanitizes_identifiers():
    schema = Schema(tables=[Table(name="weird name-1", columns=[Column("my col", "VARCHAR(10)")])])
    out = to_mermaid(analyze(schema))
    assert "weird_name_1 {" in out and "VARCHAR my_col" in out


def test_notes_reach_the_terminal_and_the_page(tmp_path, capsys):
    snap = tmp_path / "schema.json"
    schema = Schema(tables=[Table(name="t", columns=[Column("id", "INT")])], notes=["Index sizes were left out"])
    snap.write_text(json.dumps(schema.to_dict()))
    out = tmp_path / "graph.html"
    assert main(["html", str(snap), "-o", str(out)]) == 0
    assert "note: Index sizes were left out" in capsys.readouterr().err
    data = out.read_text(encoding="utf-8").split('<script id="dbsight-data" type="application/json">')[1].split("</script>")[0]
    assert json.loads(data)["meta"]["notes"] == ["Index sizes were left out"]
