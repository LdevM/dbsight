"""Command line interface.

    dbsight html     URL   -> interactive HTML graph
    dbsight report   URL   -> findings in the terminal / Markdown / JSON (CI friendly)
    dbsight export   URL   -> Mermaid, Graphviz DOT, JSON report or schema snapshot
    dbsight diff OLD NEW   -> what changed between two schemas, and which findings it brought
    dbsight context  URL   -> compact Markdown for AI assistants (schema, findings, caveats)
    dbsight baseline URL   -> accept the current findings as known debt (dbsight-baseline.json)
    dbsight init           -> write a starter dbsight.toml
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
from .analysis import RULE_NAMES, SEVERITIES, Ignore, IgnoreError, analyze
from .baseline import DEFAULT_FILE as BASELINE_FILE
from .baseline import Baseline, BaselineEntry, BaselineError, load_baseline
from .config import CONFIG_FILE, Config, ConfigError, init_text, resolve_config
from .context import DEFAULT_DEPTH, ContextOptions, estimate_tokens, to_context, unmatched_focus
from .diff import STATS_RULES, diff, exclude_tables, without_views
from .introspect import IntrospectionError, introspect
from .model import Schema
from .present import GROUP_BY, ReportOptions, parse_explain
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


def _common(p: argparse.ArgumentParser, url: bool = True, stats: bool = True, baseline: bool = True) -> None:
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
    if baseline:
        p.add_argument("--baseline", metavar="FILE",
                       help="findings accepted as known debt (written by dbsight baseline): listed as "
                            "accepted, not counted by --fail-on")
        p.add_argument("--no-baseline", action="store_true", help="ignore the baseline file of the config")
    p.add_argument("--config", metavar="PATH",
                   help=f"read options from this file (default: the nearest {CONFIG_FILE}, or "
                        "pyproject.toml with [tool.dbsight], from here up)")
    p.add_argument("--no-config", action="store_true", help="ignore any config file")


def _apply_config(args) -> None:
    """Merge the config file into ``args``: the command line always wins. -s and
    --fail-on replace the file's value; -x and --ignore add to it."""
    try:
        cfg = resolve_config(args.config, args.no_config)
    except ConfigError as exc:
        raise SystemExit(f"error: {exc}") from None
    args.cfg = cfg
    if cfg.path:
        print(f"config: {_shown_path(cfg.path)}", file=sys.stderr)
    for w in cfg.warnings:
        print(f"warning: {w}", file=sys.stderr)
    args.schema = args.schema or cfg.schemas
    args.exclude = cfg.exclude + (args.exclude or [])
    args.no_views = args.no_views or cfg.views is False
    if hasattr(args, "no_stats"):
        args.no_stats = args.no_stats or cfg.stats is False
    if hasattr(args, "fail_on"):
        args.fail_on = args.fail_on or cfg.fail_on
    if hasattr(args, "fail_on_stale"):
        args.fail_on_stale = args.fail_on_stale or bool(cfg.fail_on_stale)
    args.baseline_path = None
    if hasattr(args, "no_baseline"):
        if args.baseline:
            args.baseline_path = Path(args.baseline)
        elif cfg.baseline and not args.no_baseline:
            args.baseline_path = cfg.baseline
    if hasattr(args, "with_stats"):
        args.with_stats = args.with_stats or bool(cfg.diff_with_stats)
    args.ignores = cfg.ignore + [Ignore(rule) for rule in args.ignore or []]
    if hasattr(args, "explain"):
        args.opts = _report_options(args, cfg)


def _report_options(args, cfg: Config) -> ReportOptions:
    """Layout of text/Markdown reports: command line, then [report], then defaults."""
    d = ReportOptions()
    try:
        explain = parse_explain(args.explain) if args.explain else tuple(cfg.explain or ())
    except ValueError as exc:
        raise SystemExit(f"error: --explain: no rule named {exc} (use 'all' or one of: "
                         f"{', '.join(RULE_NAMES)})") from None
    def pick(cli, conf, default):
        return next((v for v in (cli, conf) if v is not None), default)
    return ReportOptions(
        group_by=pick(getattr(args, "group_by", None), cfg.group_by, d.group_by),
        top=pick(getattr(args, "top", None), cfg.top, d.top),
        explain=explain,
        min_severity=pick(args.min_severity, cfg.min_severity, d.min_severity),
        fold=pick(args.fold, cfg.fold, d.fold),
    )


def _top(value: str) -> int:
    n = int(value)
    if n < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return n


def _layout_args(p: argparse.ArgumentParser, report: bool = True) -> None:
    """Options that change how findings are shown, never which ones count (--fail-on)."""
    if report:
        p.add_argument("--group-by", choices=GROUP_BY,
                       help="list findings by severity (default), rule or table")
        p.add_argument("--top", type=_top, metavar="N",
                       help="size of the 'start here' list of fixes (default: 5; 0 hides it)")
    p.add_argument("--explain", action="append", metavar="RULE",
                   help="explain these rules and show their SQL fixes, like -v but only for them "
                        "(repeatable or comma separated; 'all' = -v)")
    p.add_argument("--min-severity", choices=SEVERITIES, metavar="SEVERITY",
                   help="hide less severe findings; they are still counted, and --fail-on still sees them")
    p.add_argument("--fold", action=argparse.BooleanOptionalAction, default=None,
                   help="show a rule that fires 2+ times as one block: explanation once, then the list "
                        "and one SQL script (default: on; --no-fold lists every finding on its own)")


def _shown_path(path: Path) -> str:
    """Relative to the working directory: reports may be shared, home folders shouldn't."""
    try:
        return os.path.relpath(path.resolve(), Path.cwd().resolve())
    except ValueError:  # another drive on Windows
        return path.name


def _baseline(args) -> Baseline | None:
    path = getattr(args, "baseline_path", None)
    if path is None:
        return None
    try:
        return load_baseline(path, _shown_path(path))
    except BaselineError as exc:
        raise SystemExit(f"error: {exc}") from None


def _analyze(schema: Schema, args, baseline: Baseline | None = None, warn: bool = True):
    cfg: Config = args.cfg
    if baseline is None:
        baseline = _baseline(args)
    try:
        report = analyze(schema, ignore=args.ignores, thresholds=cfg.thresholds, baseline=baseline,
                         exclude=args.exclude or [])
    except IgnoreError as exc:
        raise SystemExit(f"error: {exc}") from None
    report.config = _shown_path(cfg.path) if cfg.path else None
    stale = [e for e in report.stale if e.checked]
    if warn and stale:
        print(f"warning: {len(stale)} stale {'entry' if len(stale) == 1 else 'entries'} "
              f"(no finding matches them any more): {', '.join(e.label for e in stale[:5])}"
              + (" …" if len(stale) > 5 else "") + _stale_tip(stale), file=sys.stderr)
    return report


def _stale_tip(stale) -> str:
    tips = []
    if any(e.kind == "baseline" for e in stale):
        tips.append("dbsight baseline --prune")
    if any(e.kind == "ignore" for e in stale):
        tips.append("remove the ids from [[ignore]]")
    return f"; clean up with: {' / '.join(tips)}"


def _color(output: str | None) -> bool:
    return output in (None, "-") and sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _fails(findings, fail_on: str | None) -> bool:
    if not fail_on:
        return False
    threshold = SEVERITIES.index(fail_on)
    return any(SEVERITIES.index(f.severity) <= threshold for f in findings)


def cmd_html(args) -> int:
    report = _analyze(load_schema(args.url, args), args)
    out = Path(args.output)
    out.write_text(to_html(report), encoding="utf-8")
    s = report.summary()
    print(f"wrote {out}  ({s['tables']} tables, {s['relations']} relations, "
          f"{s['orphans']} orphans, {len(report.findings)} findings)", file=sys.stderr)
    if args.open:
        _open(out)
    return 0


def cmd_report(args) -> int:
    report = _analyze(load_schema(args.url, args), args, warn=False)  # the report lists them
    if args.format == "markdown":
        text = to_markdown(report, args.opts)
    elif args.format == "json":
        text = to_json(report)
    else:
        text = to_text(report, color=_color(args.output), verbose=args.verbose, opts=args.opts)
    _write(text, args.output)
    if _fails(report.findings, args.fail_on):
        return 1
    if args.fail_on_stale and any(e.checked for e in report.stale):
        print("error: stale baseline entries or [[ignore]] ids (--fail-on-stale)" + _stale_tip(report.stale),
              file=sys.stderr)
        return 1
    return 0


def cmd_export(args) -> int:
    schema = load_schema(args.url, args)
    if args.format == "schema":
        text = json.dumps(schema.to_dict(), indent=2, ensure_ascii=False) + "\n"
    else:
        report = _analyze(schema, args)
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
    try:
        result = diff(old, new, ignore=args.ignores, with_stats=args.with_stats, thresholds=args.cfg.thresholds,
                      config=_shown_path(args.cfg.path) if args.cfg.path else None, baseline=_baseline(args),
                      old_label=_label(args.old, old),
                      new_label=_label(args.new or os.environ.get("DATABASE_URL"), new))
    except IgnoreError as exc:
        raise SystemExit(f"error: {exc}") from None
    if args.format == "markdown":
        text = to_diff_markdown(result, args.opts)
    elif args.format == "json":
        text = to_diff_json(result)
    else:
        text = to_diff_text(result, color=_color(args.output), verbose=args.verbose, opts=args.opts)
    _write(text, args.output)
    return 1 if _fails(result.new_findings, args.fail_on) else 0


def _source(source: str | None) -> str:
    """How the schema was read, for the context's header. Never the URL."""
    source = source or os.environ.get("DATABASE_URL") or ""
    if "://" not in source and Path(source).suffix.lower() == ".json":
        return f"snapshot file ({Path(source).name})"
    from datetime import date
    return f"live database read on {date.today().isoformat()}"


def cmd_context(args) -> int:
    cfg: Config = args.cfg
    schema = exclude_tables(load_schema(args.url, args), args.exclude or [])
    report = _analyze(schema, args)
    focus = tuple(args.focus or ())
    missing = unmatched_focus(report, focus)
    if missing:
        raise SystemExit(f"error: --focus {', '.join(missing)}: no table or view matches")
    if args.depth is not None and not focus:
        print("warning: --depth only applies with --focus", file=sys.stderr)
    def pick(cli, conf, default):
        return next((v for v in (cli, conf) if v is not None), default)
    opts = ContextOptions(
        focus=focus,
        depth=pick(args.depth, cfg.context_depth, DEFAULT_DEPTH),
        full=pick(args.full, cfg.context_full, False),
        max_tokens=pick(args.max_tokens, cfg.context_max_tokens, 0) or None,
        source=_source(args.url),
        exclude=tuple(args.exclude or ()),
    )
    text = to_context(report, opts)
    _write(text, args.output)
    print(f"context: ~{estimate_tokens(text):,} tokens (characters / 4)", file=sys.stderr)
    return 0


def cmd_baseline(args) -> int:
    """Write the current findings as the baseline, keeping the reasons of entries that
    still match. Stale entries stay unless --prune; entries this run couldn't check
    (rule not run, table not read) always stay."""
    out = Path(args.output) if args.output else (args.cfg.baseline or Path(BASELINE_FILE))
    shown = _shown_path(out)
    old = None
    if out.exists():
        try:
            old = load_baseline(out, shown)
        except BaselineError as exc:
            raise SystemExit(f"error: {exc}") from None
    schema = exclude_tables(load_schema(args.url, args), args.exclude or [])
    report = _analyze(schema, args, baseline=old or Baseline([], shown), warn=False)
    current = report.findings + [a.finding for a in report.accepted]
    matched, _ = (old or Baseline()).match(current)
    entries = [BaselineEntry.from_finding(f, matched[n].reason if n in matched else None)
               for n, f in enumerate(current)]
    stale = [e for e in report.stale if e.kind == "baseline"]
    pruned = [e for e in stale if e.checked] if args.prune else []
    kept_stale = [e for e in stale if e not in pruned]
    entries += [BaselineEntry(rule=e.rule or "", severity=e.severity or "info", table=e.table,
                              subject=e.subject, id=e.id, reason=e.reason) for e in kept_stale]
    out.write_text(Baseline(entries).to_json(), encoding="utf-8")
    added = len(current) - len(matched)
    # Entries whose finding an ignore now hides: the ignore took over.
    taken = len(old.entries) - len(matched) - len(stale) if old else 0
    parts = [f"{len(entries)} entries", f"{added} added", f"{len(matched)} kept"]
    if pruned:
        parts.append(f"{len(pruned)} stale removed")
    if taken:
        parts.append(f"{taken} removed because an [[ignore]] now hides {'it' if taken == 1 else 'them'}")
    print(f"wrote {shown}: " + ", ".join(parts), file=sys.stderr)
    checked = [e for e in kept_stale if e.checked]
    if checked:
        print(f"warning: {len(checked)} stale {'entry' if len(checked) == 1 else 'entries'} kept "
              f"(fixed or changed): {', '.join(e.label for e in checked[:5])}"
              + (" …" if len(checked) > 5 else "") + "; remove them with --prune", file=sys.stderr)
    unsure = [e for e in kept_stale if not e.checked]
    if unsure:
        print(f"note: {len(unsure)} {'entry' if len(unsure) == 1 else 'entries'} kept without checking: "
              + "; ".join(sorted({e.why for e in unsure})), file=sys.stderr)
    return 0


def cmd_demo(args) -> int:
    from .demo import build_demo_db

    tmp = Path(tempfile.gettempdir()) / "dbsight-demo.db"
    build_demo_db(tmp)
    args.url = str(tmp)
    args.schema, args.exclude, args.ignores, args.cfg = None, [], [], Config()  # never a config file
    args.baseline_path = None
    args.no_stats = args.no_views = False
    print(f"demo database: {tmp}", file=sys.stderr)
    return cmd_html(args)


def cmd_init(args) -> int:
    out = Path(args.output)
    if out.exists() and not args.force:
        raise SystemExit(f"error: {out} already exists (use --force to overwrite it)")
    out.write_text(init_text(), encoding="utf-8")
    print(f"wrote {out}: uncomment what you want to change", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="dbsight",
        description="See your whole database as a graph and find what to optimize.",
        epilog="Examples:\n"
               "  dbsight demo\n"
               "  dbsight html postgresql://user:pass@localhost/shop --open\n"
               "  dbsight report mysql+pymysql://root@localhost/shop -v\n"
               "  dbsight report $DATABASE_URL --fail-on high      # in CI\n"
               "  dbsight baseline $DATABASE_URL                   # accept today's findings as known debt\n"
               "  dbsight export app.db -f mermaid -o schema.md\n"
               "  dbsight diff schema.json $DATABASE_URL -f markdown --fail-on high\n"
               "  dbsight context $DATABASE_URL --focus orders | pbcopy  # for an AI assistant\n"
               "  dbsight init                                     # starter dbsight.toml",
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
                        "(high, medium, low, info); findings accepted in the baseline don't count")
    r.add_argument("--fail-on-stale", action="store_true", default=None,
                   help="exit with status 1 if a baseline entry or an [[ignore]] id no longer matches any "
                        "finding (fixed or changed), so the files get cleaned up")
    _layout_args(r)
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
    _layout_args(df, report=False)
    df.set_defaults(func=cmd_diff)

    c = sub.add_parser("context", help="compact Markdown about the database for AI assistants",
                       description="Print what an AI assistant needs to answer questions about the database: "
                       "one line per table (columns, keys, relations, indexes, rows, size, reads), views, "
                       "findings with stable ids and SQL fixes, and caveats (statistics age, what wasn't "
                       "checked or was left out). Never includes connection details or row values.")
    _common(c)
    c.add_argument("-o", "--output", help="write to a file instead of stdout")
    c.add_argument("--focus", action="append", metavar="GLOB",
                   help="only these tables or views and their neighbours (repeatable), e.g. --focus 'order*'")
    c.add_argument("--depth", type=_top, metavar="N",
                   help=f"relationship hops around --focus tables, both directions (default: {DEFAULT_DEPTH})")
    c.add_argument("--full", action=argparse.BooleanOptionalAction, default=None,
                   help="also column defaults and comments, ON DELETE, index names and scans, view SQL")
    c.add_argument("--max-tokens", type=_top, metavar="N",
                   help="shorten to about N tokens: SQL, info findings, explanations, types and columns "
                        "go first, tables last (default: no limit)")
    c.set_defaults(func=cmd_context)

    b = sub.add_parser("baseline", help="accept the current findings as known debt (a file to commit)",
                       description="Write every current finding to a baseline file. Reports, diff, context and "
                       "the HTML page given --baseline (or baseline = ... in dbsight.toml) then list those as "
                       "accepted, and --fail-on only counts new ones. Running it again adds new findings and "
                       "keeps the reasons written in the file; entries that no longer match stay until --prune.")
    _common(b, baseline=False)
    b.add_argument("-o", "--output", metavar="FILE",
                   help=f"file to write (default: baseline in dbsight.toml, else {BASELINE_FILE})")
    b.add_argument("--prune", action="store_true",
                   help="remove entries no finding matches any more (fixed or changed)")
    b.set_defaults(func=cmd_baseline)

    i = sub.add_parser("init", help=f"write a starter {CONFIG_FILE} with every option commented out")
    i.add_argument("-o", "--output", default=CONFIG_FILE, help=f"file to write (default: {CONFIG_FILE})")
    i.add_argument("--force", action="store_true", help="overwrite the file if it exists")
    i.set_defaults(func=cmd_init)

    d = sub.add_parser("demo", help="open the graph of a bundled sample database")
    d.add_argument("-o", "--output", default="dbsight-demo.html")
    d.add_argument("--no-open", dest="open", action="store_false", help="don't open the browser")
    d.set_defaults(func=cmd_demo)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if hasattr(args, "config"):
        _apply_config(args)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
