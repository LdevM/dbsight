"""Command line interface.

    dbsight html     URL   -> interactive HTML graph
    dbsight report   URL   -> findings in the terminal / Markdown / JSON (CI friendly)
    dbsight export   URL   -> Mermaid, Graphviz DOT, JSON report or schema snapshot
    dbsight diff OLD NEW   -> what changed between two schemas, and which findings it brought
    dbsight demo           -> try it on a bundled sample database
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import webbrowser
from pathlib import Path

from . import __version__
from .analysis import RULES, SEVERITIES, analyze
from .diff import STATS_RULES, diff, exclude_tables, without_views
from .introspect import IntrospectionError, introspect
from .model import Schema
from .render import (
    to_diff_json,
    to_diff_markdown,
    to_diff_text,
    to_dot,
    to_html,
    to_json,
    to_markdown,
    to_mermaid,
    to_text,
)

RULE_NAMES = sorted({r.__name__.removeprefix("rule_").replace("_", "-") for r in RULES})


def _mask(url: str) -> str:
    return re.sub(r"(://[^:/@]+:)[^@]+@", r"\1***@", url)


def load_schema(source: str | None, args) -> Schema:
    """``source`` may be a SQLAlchemy URL, a SQLite file or a JSON snapshot."""
    schema = _load_schema(source, args)
    for note in schema.notes:  # e.g. a missing grant that left sizes out
        print(f"note: {note}", file=sys.stderr)
    return schema


def _load_schema(source: str | None, args) -> Schema:
    schema = _read_schema(source, args)
    return without_views(schema) if args.no_views else schema


def _read_schema(source: str | None, args) -> Schema:
    source = source or os.environ.get("DATABASE_URL")
    if not source:
        raise SystemExit("error: give a database URL (or set DATABASE_URL). Example:\n"
                         "  dbsight html postgresql://user:pass@localhost:5432/mydb")
    path = Path(source)
    if "://" not in source and path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("format") in ("dbsight-report", "dbgraph-report"):  # dbgraph = pre-rename name
            data = data["schema"]
        return Schema.from_dict(data)
    if "://" not in source:
        if not path.exists():
            raise SystemExit(f"error: '{source}' is neither a database URL nor an existing file")
        source = f"sqlite:///{path.resolve()}"
    try:
        return introspect(source, schemas=args.schema or None, exclude=args.exclude or [],
                          stats=not args.no_stats, views=not args.no_views)
    except IntrospectionError as exc:
        raise SystemExit(f"error: {_mask(str(exc))}") from None


def _write(text: str, output: str | None) -> None:
    if output in (None, "-"):
        sys.stdout.write(text)
    else:
        Path(output).write_text(text, encoding="utf-8")
        print(f"wrote {output}", file=sys.stderr)


def _open(path: Path) -> None:
    try:
        webbrowser.open(path.resolve().as_uri())
    except Exception:
        pass


def _common(p: argparse.ArgumentParser, url: bool = True, stats: bool = True) -> None:
    if url:
        p.add_argument("url", nargs="?", help="SQLAlchemy URL, SQLite file or dbsight JSON snapshot "
                       "(default: $DATABASE_URL)")
    p.add_argument("-s", "--schema", action="append", metavar="NAME",
                   help="database schema to read (repeatable; default: the default schema)")
    p.add_argument("-x", "--exclude", action="append", metavar="GLOB",
                   help="skip tables and views matching a glob, e.g. -x 'django_*' (repeatable)")
    p.add_argument("--no-views", action="store_true",
                   help="leave views and materialized views out")
    p.add_argument("--ignore", action="append", metavar="RULE", choices=RULE_NAMES,
                   help="don't report this rule (repeatable): " + ", ".join(RULE_NAMES))
    if stats:
        p.add_argument("--no-stats", action="store_true",
                       help="don't collect row counts, usage counters or sizes on disk")


def _color(output: str | None) -> bool:
    return output in (None, "-") and sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _fails(findings, fail_on: str | None) -> bool:
    if not fail_on:
        return False
    threshold = SEVERITIES.index(fail_on)
    return any(SEVERITIES.index(f.severity) <= threshold for f in findings)


def cmd_html(args) -> int:
    report = analyze(load_schema(args.url, args), ignore=args.ignore or [])
    out = Path(args.output)
    out.write_text(to_html(report), encoding="utf-8")
    s = report.summary()
    print(f"wrote {out}  ({s['tables']} tables, {s['relations']} relations, "
          f"{s['orphans']} orphans, {len(report.findings)} findings)", file=sys.stderr)
    if args.open:
        _open(out)
    return 0


def cmd_report(args) -> int:
    report = analyze(load_schema(args.url, args), ignore=args.ignore or [])
    if args.format == "markdown":
        text = to_markdown(report)
    elif args.format == "json":
        text = to_json(report)
    else:
        text = to_text(report, color=_color(args.output), verbose=args.verbose)
    _write(text, args.output)
    return 1 if _fails(report.findings, args.fail_on) else 0


def cmd_export(args) -> int:
    schema = load_schema(args.url, args)
    if args.format == "schema":
        text = json.dumps(schema.to_dict(), indent=2, ensure_ascii=False) + "\n"
    else:
        report = analyze(schema, ignore=args.ignore or [])
        if args.format == "mermaid":
            text = to_mermaid(report, include_inferred=not args.no_inferred, columns=not args.no_columns)
        elif args.format == "dot":
            text = to_dot(report, include_inferred=not args.no_inferred)
        else:
            text = to_json(report)
    _write(text, args.output)
    return 0


def _label(source: str | None, schema: Schema) -> str:
    """How a side is named in the diff. Never the URL: it may end up in a PR comment."""
    if source and "://" not in source:
        return Path(source).name
    return f"{schema.dialect}:{schema.database or 'database'}"


def cmd_diff(args) -> int:
    args.no_stats = not args.with_stats
    exclude = args.exclude or []
    old = exclude_tables(load_schema(args.old, args), exclude)
    new = exclude_tables(load_schema(args.new, args), exclude)
    result = diff(old, new, ignore=args.ignore or [], with_stats=args.with_stats,
                  old_label=_label(args.old, old), new_label=_label(args.new or os.environ.get("DATABASE_URL"), new))
    if args.format == "markdown":
        text = to_diff_markdown(result)
    elif args.format == "json":
        text = to_diff_json(result)
    else:
        text = to_diff_text(result, color=_color(args.output), verbose=args.verbose)
    _write(text, args.output)
    return 1 if _fails(result.new_findings, args.fail_on) else 0


def cmd_demo(args) -> int:
    from .demo import build_demo_db

    tmp = Path(tempfile.gettempdir()) / "dbsight-demo.db"
    build_demo_db(tmp)
    args.url = str(tmp)
    args.schema = args.exclude = args.ignore = None
    args.no_stats = args.no_views = False
    print(f"demo database: {tmp}", file=sys.stderr)
    return cmd_html(args)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="dbsight",
        description="See your whole database as a graph and find what to optimize.",
        epilog="Examples:\n"
               "  dbsight demo\n"
               "  dbsight html postgresql://user:pass@localhost/shop --open\n"
               "  dbsight report mysql+pymysql://root@localhost/shop -v\n"
               "  dbsight report $DATABASE_URL --fail-on high      # in CI\n"
               "  dbsight export app.db -f mermaid -o schema.md\n"
               "  dbsight diff schema.json $DATABASE_URL -f markdown --fail-on high",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("-V", "--version", action="version", version=f"dbsight {__version__}")
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")

    h = sub.add_parser("html", help="generate an interactive HTML graph")
    _common(h)
    h.add_argument("-o", "--output", default="dbsight.html", help="output file (default: dbsight.html)")
    h.add_argument("--open", action="store_true", help="open the result in your browser")
    h.set_defaults(func=cmd_html)

    r = sub.add_parser("report", help="print optimization findings")
    _common(r)
    r.add_argument("-f", "--format", choices=["text", "markdown", "json"], default="text")
    r.add_argument("-o", "--output", help="write to a file instead of stdout")
    r.add_argument("-v", "--verbose", action="store_true", help="explain each finding and show the SQL fix")
    r.add_argument("--fail-on", choices=SEVERITIES, metavar="SEVERITY",
                   help="exit with status 1 if there is a finding at this severity or worse "
                        "(high, medium, low, info)")
    r.set_defaults(func=cmd_report)

    e = sub.add_parser("export", help="export the graph as Mermaid, DOT or JSON")
    _common(e)
    e.add_argument("-f", "--format", choices=["mermaid", "dot", "json", "schema"], default="mermaid",
                   help="mermaid (ER diagram), dot (Graphviz), json (full report), "
                        "schema (snapshot you can feed back to dbsight)")
    e.add_argument("-o", "--output", help="write to a file instead of stdout")
    e.add_argument("--no-inferred", action="store_true", help="leave inferred relations out")
    e.add_argument("--no-columns", action="store_true", help="mermaid: tables only, no columns")
    e.set_defaults(func=cmd_export)

    df = sub.add_parser("diff", help="compare two schemas: changes plus new and resolved findings",
                        description="Compare two schemas (snapshot JSON, database URL or SQLite file, in "
                        "any combination): tables, columns, primary keys, foreign keys and indexes "
                        "added, removed or changed, plus the findings the change introduced or resolved.")
    df.add_argument("old", help="the schema before: snapshot (dbsight export -f schema), URL or SQLite file")
    df.add_argument("new", nargs="?", help="the schema after (default: $DATABASE_URL)")
    _common(df, url=False, stats=False)
    df.add_argument("-f", "--format", choices=["text", "markdown", "json"], default="text")
    df.add_argument("-o", "--output", help="write to a file instead of stdout")
    df.add_argument("-v", "--verbose", action="store_true", help="explain each new finding and show the SQL fix")
    df.add_argument("--fail-on", choices=SEVERITIES, metavar="SEVERITY",
                    help="exit with status 1 if the change introduces a finding at this severity or worse "
                         "(findings that were already there don't count)")
    df.add_argument("--with-stats", action="store_true",
                    help="also compare findings that depend on row counts and usage counters "
                         f"({', '.join(STATS_RULES)}); off by default because they follow traffic, "
                         "not migrations")
    df.set_defaults(func=cmd_diff)

    d = sub.add_parser("demo", help="open the graph of a bundled sample database")
    d.add_argument("-o", "--output", default="dbsight-demo.html")
    d.add_argument("--no-open", dest="open", action="store_false", help="don't open the browser")
    d.set_defaults(func=cmd_demo)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
