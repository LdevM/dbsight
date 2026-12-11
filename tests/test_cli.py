import json

import pytest

from dbgraph.analysis import analyze
from dbgraph.cli import main
from dbgraph.model import Column, Schema, Table
from dbgraph.render import to_html, to_mermaid


def test_html_command(demo_db, tmp_path):
    out = tmp_path / "graph.html"
    assert main(["html", str(demo_db), "-o", str(out)]) == 0
    html = out.read_text()
    assert html.startswith("<!DOCTYPE html>")
    assert "__DATA__" not in html and "__VENDOR__" not in html
    data = html.split('<script id="dbgraph-data" type="application/json">')[1].split("</script>")[0]
    payload = json.loads(data)
    assert payload["summary"]["tables"] == 26


def test_report_fail_on(demo_db, capsys):
    assert main(["report", str(demo_db), "--fail-on", "high"]) == 1
    assert main(["report", str(demo_db), "--ignore", "no-primary-key", "--ignore", "orphan-table",
                 "--fail-on", "high"]) == 0
    assert "fk-without-index" in capsys.readouterr().out


def test_report_formats(demo_db, capsys):
    main(["report", str(demo_db), "-f", "json"])
    assert json.loads(capsys.readouterr().out)["format"] == "dbgraph-report"
    main(["report", str(demo_db), "-f", "markdown"])
    assert capsys.readouterr().out.startswith("# dbgraph report")


def test_export_and_snapshot_roundtrip(demo_db, tmp_path, capsys):
    snap = tmp_path / "schema.json"
    main(["export", str(demo_db), "-f", "schema", "-o", str(snap)])
    # a snapshot can be analyzed without the database
    main(["report", str(snap), "-f", "json"])
    assert json.loads(capsys.readouterr().out)["summary"]["tables"] == 26
    main(["export", str(snap), "-f", "mermaid"])
    assert capsys.readouterr().out.startswith("erDiagram")
    main(["export", str(snap), "-f", "dot"])
    assert capsys.readouterr().out.startswith("digraph dbgraph")


def test_exclude(demo_db, capsys):
    main(["report", str(demo_db), "-f", "json", "-x", "legacy_*", "-x", "import_tmp"])
    assert json.loads(capsys.readouterr().out)["summary"]["tables"] == 24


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
