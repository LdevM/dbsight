"""``dbsight context``: a compact Markdown summary of a database for AI assistants.

The output is read by a model, not by people: it says each fact once, in as few
tokens as it can, and spells out what dbsight doesn't know (statistics age, rules
that couldn't run, what was left out) so the assistant doesn't fill the gaps with
guesses. It never contains connection details or row values.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace

from . import __version__
from .analysis import RULE_DOCS, RULE_NAMES, Edge, Finding, Report, human_bytes
from .model import Column, Index, Table, View
from .present import ReportOptions, counts, group, sql_script

DEFAULT_DEPTH = 1
COMMENT_CHARS = 80

# What --max-tokens drops, in this order, before giving up and going over budget.
SHORTEN_STEPS = (
    ("sql", "SQL fixes left out (ask for `dbsight report -v` or `--explain RULE`)"),
    ("info", "info findings shown as counts only"),
    ("prose", "rule explanations and comments left out"),
    ("types", "column types left out (names, keys and relations kept)"),
)
# Last resort, table by table (least used first): name, stats and relations only.
COLLAPSE_NOTE = ("columns and indexes left out for {n} of {total} tables, the least used ones without "
                 "findings first (listed by name with their relations)")


@dataclass
class ContextOptions:
    focus: tuple[str, ...] = ()  # globs of tables/views to center on; empty = everything
    depth: int = DEFAULT_DEPTH  # relationship hops around the focused tables
    full: bool = False  # defaults, column comments, ON DELETE, index names, view SQL
    max_tokens: int | None = None  # estimated as characters / 4
    source: str | None = None  # how the schema was read, e.g. "snapshot file schema.json"
    exclude: tuple[str, ...] = ()  # -x globs, to say what was left out


@dataclass
class _Scope:
    tables: list[Table]
    views: list[View]
    left_out: list[str] = field(default_factory=list)  # ids not shown (focus)


def estimate_tokens(text: str) -> int:
    return len(text) // 4


# --------------------------------------------------------------------------- #
# Focus
# --------------------------------------------------------------------------- #


def _matches(obj_id: str, name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(obj_id, p) for p in patterns)


def unmatched_focus(report: Report, focus: Iterable[str]) -> list[str]:
    """Focus globs that match no table or view (most likely a typo)."""
    objs = [(t.id, t.name) for t in report.schema.tables] + [(v.id, v.name) for v in report.schema.views]
    return [p for p in focus if not any(_matches(i, n, [p]) for i, n in objs)]


def _scope(report: Report, opts: ContextOptions) -> _Scope:
    schema = report.schema
    if not opts.focus:
        return _Scope(list(schema.tables), list(schema.views))
    objs = [(t.id, t.name) for t in schema.tables] + [(v.id, v.name) for v in schema.views]
    keep = {i for i, n in objs if _matches(i, n, opts.focus)}
    # Relationship hops, both directions: declared and inferred foreign keys, and views
    # to the tables they read.
    near: dict[str, set[str]] = {}
    for e in report.edges:
        near.setdefault(e.source, set()).add(e.target)
        near.setdefault(e.target, set()).add(e.source)
    frontier = set(keep)
    for _ in range(max(0, opts.depth)):
        frontier = {n for i in frontier for n in near.get(i, ())} - keep
        keep |= frontier
    # Views that read what's kept, however far: they say how the data is used.
    changed = True
    while changed:
        changed = False
        for v in schema.views:
            if v.id not in keep and any(d in keep for d in v.depends_on):
                keep.add(v.id)
                changed = True
    return _Scope(
        [t for t in schema.tables if t.id in keep],
        [v for v in schema.views if v.id in keep],
        [i for i, _ in objs if i not in keep],
    )


# --------------------------------------------------------------------------- #
# Formatting helpers
# --------------------------------------------------------------------------- #

_TYPES = [
    (re.compile(r"\btimestamp with time zone\b"), "timestamptz"),
    (re.compile(r"\btimestamp without time zone\b"), "timestamp"),
    (re.compile(r"\btime with time zone\b"), "timetz"),
    (re.compile(r"\btime without time zone\b"), "time"),
    (re.compile(r"\bcharacter varying\b"), "varchar"),
    (re.compile(r"\bdouble precision\b"), "double"),
]


def short_type(t: str) -> str:
    t = (t or "?").lower()
    for rx, repl in _TYPES:
        t = rx.sub(repl, t)
    return t.replace(" ", "")


def compact(n: int) -> str:
    """12345 -> "12k", 1234567 -> "1.2M": exact counts aren't the point here."""
    for div, unit in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "k")):
        if abs(n) >= div:
            v = n / div
            return (f"{v:.1f}" if v < 10 else f"{v:.0f}").removesuffix(".0") + unit
    return str(n)


def _one_line(text: str, limit: int | None) -> str:
    text = " ".join(text.split())
    if limit and len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


class _Namer:
    """Drops the prefix of the main schema (the one most objects are in): "public." on
    every reference is pure noise. Objects in other schemas keep theirs."""

    def __init__(self, ids: Iterable[str]):
        per_schema: dict[str, int] = {}
        for i in ids:
            if "." in i:
                schema = i.split(".", 1)[0]
                per_schema[schema] = per_schema.get(schema, 0) + 1
        self.single = (max(sorted(per_schema), key=lambda k: per_schema[k])) if per_schema else None
        self.several = len(per_schema) > 1

    def __call__(self, obj_id: str) -> str:
        if self.single and obj_id.startswith(self.single + "."):
            return obj_id[len(self.single) + 1:]
        return obj_id

    def text(self, s: str) -> str:
        """The same, inside free text such as a finding's subject or facts."""
        if not self.single:
            return s
        return re.sub(rf"(?<![\w.\"]){re.escape(self.single)}\.(?=\w)", "", s)


def _stats(o: Table | View, exact: bool) -> str:
    parts = []
    if o.row_count == 0:
        parts.append("empty")
    elif o.row_count is not None:
        parts.append(f"{'' if exact else '~'}{compact(o.row_count)} rows")
    if o.total_bytes:
        parts.append(human_bytes(o.total_bytes).replace(" ", ""))
    if o.reads is not None:
        parts.append(f"{compact(o.reads)} {'read' if o.reads == 1 else 'reads'}")
    return f" ({', '.join(parts)})" if parts else ""


def _index(ix: Index, full: bool) -> str:
    prefix = "uniq" if ix.unique else ""
    if not ix.is_plain_btree:
        prefix += ("-" if prefix else "") + ix.method
    s = f"{prefix}({', '.join(ix.columns)})"
    if ix.include:
        s += f" include({', '.join(ix.include)})"
    if ix.where:
        s += f" where {_one_line(ix.where, None)}"
    if full:
        extra = [ix.name] if ix.name else []
        if ix.scans is not None:
            extra.append(f"{compact(ix.scans)} scans")
        if extra:
            s += f" [{', '.join(extra)}]"
    return s


def _is_pk_index(ix: Index, t: Table) -> bool:
    return ix.unique and not ix.where and ix.is_plain_btree and ix.columns == t.primary_key


# --------------------------------------------------------------------------- #
# Schema section
# --------------------------------------------------------------------------- #


def _table_lines(t: Table, rels: list[Edge], name: _Namer, full: bool, drop: set[str], exact: bool,
                 collapsed: bool = False) -> list[str]:
    single = {}  # column -> its relation, when the relation is on that one column
    multi = []
    for e in rels:
        if len(e.columns) == 1:
            single.setdefault(e.columns[0], e)
        else:
            multi.append(e)
    fk_actions = {tuple(fk.columns): fk for fk in t.foreign_keys}

    def rel(e: Edge, cols: str) -> str:
        arrow = "~→" if e.kind == "inferred" else "→"
        target = name(e.target) + (f".{', '.join(e.ref_columns)}" if len(e.ref_columns) == 1
                                   else f"({', '.join(e.ref_columns)})")
        s = f"{cols}{arrow}{target}"
        fk = fk_actions.get(tuple(e.columns))
        if full and e.kind == "fk" and fk and fk.on_delete:
            s += f" on-delete-{fk.on_delete.lower().replace(' ', '-')}"
        return s

    def col(c: Column) -> str:
        if "types" in drop:
            s = c.name
        else:
            s = f"{c.name} {short_type(c.type)}"
            if not c.nullable and c.name not in t.primary_key:
                s += "!"
        if t.primary_key == [c.name]:
            s += " PK"
        if c.name in single:
            s += " " + rel(single[c.name], "").lstrip()
        if full and c.default is not None:
            s += f" ={_one_line(c.default, 40)}"
        if full and c.comment and "prose" not in drop:
            s += f' "{_one_line(c.comment, COMMENT_CHARS)}"'
        return s

    head = f"- {name(t.id)}{_stats(t, exact)}"
    if collapsed:
        refs = sorted({name(e.target) + ("~" if e.kind == "inferred" else "") for e in rels})
        return [head + (f" →{', '.join(refs)}" if refs else "")]
    lines = [head + ": " + ", ".join(col(c) for c in t.columns)]
    if len(t.primary_key) > 1:
        lines.append(f"  PK({', '.join(t.primary_key)})")
    for e in multi:
        lines.append("  " + rel(e, f"({', '.join(e.columns)})"))
    idx = [_index(ix, full) for ix in t.indexes if not _is_pk_index(ix, t)]
    if idx:
        lines.append("  idx: " + "; ".join(idx))
    if t.comment and "prose" not in drop:
        lines.append(f'  "{_one_line(t.comment, None if full else COMMENT_CHARS)}"')
    return lines


def _view_lines(v: View, name: _Namer, full: bool, drop: set[str], exact: bool) -> list[str]:
    reads = ", ".join(name(d) for d in v.depends_on) or "?"
    head = f"- {name(v.id)}{' (materialized)' if v.materialized else ''}{_stats(v, exact)} reads {reads}"
    if not v.columns:
        lines = [head]
    else:
        lines = [head + ": " + ", ".join(c.name for c in v.columns)]
    idx = [_index(ix, full) for ix in v.indexes]
    if idx:
        lines.append("  idx: " + "; ".join(idx))
    if v.comment and "prose" not in drop:
        lines.append(f'  "{_one_line(v.comment, None if full else COMMENT_CHARS)}"')
    if full and v.definition:
        lines.append(f"  sql: {_one_line(v.definition, None)}")
    return lines


def _schema_section(report: Report, scope: _Scope, name: _Namer, full: bool, drop: set[str],
                    collapsed: set[str]) -> list[str]:
    rels: dict[str, list[Edge]] = {}
    for e in report.edges:
        if e.kind in ("fk", "inferred"):
            rels.setdefault(e.source, []).append(e)
    exact = report.schema.dialect == "sqlite"
    out = [f"## Tables ({len(scope.tables)})", ""]
    for t in scope.tables:
        out += _table_lines(t, rels.get(t.id, []), name, full, drop, exact, t.id in collapsed)
    out.append("")
    if scope.views:
        out += [f"## Views ({len(scope.views)})", ""]
        for v in scope.views:
            out += _view_lines(v, name, full, drop, exact)
        out.append("")
    return out


# --------------------------------------------------------------------------- #
# Findings section
# --------------------------------------------------------------------------- #


def _item(f: Finding, name: _Namer, sev: bool) -> str:
    label = name.text(f.subject or f.table or f.title)
    s = f"- {f.id} " + (f"[{f.severity}] " if sev else "") + label
    if f.facts:
        s += ": " + name.text(f.facts.replace("`", ""))
    return s


def _note(f: Finding, name: _Namer, sev: bool) -> str | None:
    parts = [f"[{f.severity}]"] if sev else []
    if f.facts:
        parts.append(name.text(f.facts.replace("`", "")))
    return " ".join(parts) or None


def _findings_section(report: Report, findings: list[Finding], drop: set[str], name: _Namer) -> list[str]:
    if not findings:
        return ["## Findings", "", "None in the tables shown.", ""]
    out = [f"## Findings ({len(findings)}: {counts(findings)})", ""]
    shown = [f for f in findings if not ("info" in drop and f.severity == "info")]
    info_counted = [f for f in findings if f not in shown]
    for g in group(shown, ReportOptions(group_by="rule", fold=False)):
        fs = g.findings
        doc = RULE_DOCS.get(g.key)
        sevs = list(dict.fromkeys(f.severity for f in fs))
        out.append(f"### {g.key} · {counts(fs)}" + (f" · {doc.summary}" if doc else ""))
        only_info = sevs == ["info"]
        if doc and "prose" not in drop and not only_info:
            out.append(doc.why)
        mixed = len(sevs) > 1
        script = None
        if "sql" not in drop and not only_info:
            # each fix ends with its finding's id and facts (and severity, when they differ)
            script = sql_script([replace(f, facts=_note(f, name, mixed)) for f in fs], annotate=True)
        listed = [f for f in fs if not (script and f.suggestion)]  # the script already lists the rest
        out += [_item(f, name, mixed) for f in listed]
        if script:
            out += ["```sql", script, "```"]
        out.append("")
    if info_counted:
        per_rule: dict[str, int] = {}
        for f in info_counted:
            per_rule[f.rule] = per_rule.get(f.rule, 0) + 1
        out += ["Info findings, counts only: " + ", ".join(f"{n} {r}" for r, n in per_rule.items()), ""]
    return out


# --------------------------------------------------------------------------- #
# Caveats
# --------------------------------------------------------------------------- #


def _caveats(report: Report, scope: _Scope, findings: list[Finding], hidden: list[Finding],
             opts: ContextOptions, shortened: list[str], name: _Namer) -> list[str]:
    s = report.schema
    out = ["## Caveats", ""]
    usage = any(o.reads is not None for o in [*s.tables, *s.views])
    if usage and s.stats_days is not None:
        out.append(f"- Usage counters (reads, index scans) cover the last {s.stats_days:g} days "
                   "(since the statistics were reset).")
    elif usage:
        out.append("- Usage counters (reads, index scans) cover an unknown period: the statistics "
                   "were never reset, or the reset time is unknown.")
    else:
        out.append("- No usage statistics: reads and index scans are unknown. Don't conclude that "
                   "a table or index is unused.")
    if any(t.row_count is not None for t in s.tables):
        exact = s.dialect == "sqlite"
        out.append("- Row counts are " + ("exact (COUNT(*))." if exact else
                                           "estimates from the database's statistics, not COUNT(*)."))
    not_checked: dict[str, list[str]] = {}
    for rule, why in report.not_checked.items():
        not_checked.setdefault(why, []).append(rule)
    for why, rules in not_checked.items():
        out.append(f"- Not checked: {', '.join(rules)}. Reason: {why}.")
    for note in s.notes:
        out.append(f"- Introspection: {note}")
    if opts.exclude:
        out.append(f"- Excluded by name: {', '.join(opts.exclude)}.")
    if not s.views_included:
        out.append("- Views were not read.")
    if report.ignored:
        per: dict[tuple[str, str | None], list[str]] = {}
        for i in report.ignored:
            per.setdefault((i.finding.rule, i.reason), []).append(_tagged(i.finding))
        parts = [f"{len(ids)} {rule}" + (f" ({reason})" if reason else "") + f": {', '.join(ids)}"
                 for (rule, reason), ids in per.items()]
        out.append("- Ignored on purpose by the project's config (fine as they are): " + "; ".join(parts)
                   + ". Don't suggest these again unless asked.")
    if report.accepted:
        by_rule: dict[str, list[str]] = {}
        for a in report.accepted:
            by_rule.setdefault(a.finding.rule, []).append(_tagged(a.finding))
        parts = [f"{len(ids)} {rule}: {', '.join(ids)}" for rule, ids in by_rule.items()]
        reasons = sorted({a.reason for a in report.accepted if a.reason})
        out.append(f"- Accepted as known debt in {report.baseline} ({len(report.accepted)} findings, not listed "
                   "above): " + "; ".join(parts) + "."
                   + (f" Reasons given: {'; '.join(reasons)}." if reasons else "")
                   + " The team knows about them: don't raise them unless asked; they are still real "
                   "if the question is what to fix.")
    worse = [f for f in report.findings if f.baseline_severity]
    if worse:
        out.append(f"- Got worse since accepted in the baseline: {', '.join(_tagged(f) for f in worse)}.")
    fired = {f.rule for f in report.all_findings}
    clean = [r for r in RULE_NAMES if r not in fired and r not in report.not_checked]
    if clean:
        out.append("- Checked, nothing found: " + ", ".join(clean) + ".")
    if scope.left_out:
        total = len(s.tables) + len(s.views)
        out.append(f"- Partial view: {total - len(scope.left_out)} of {total} tables and views "
                   f"(focus {', '.join(opts.focus)}, depth {opts.depth}). Not shown: "
                   + ", ".join(name(i) for i in scope.left_out) + ".")
    if hidden:
        out.append(f"- {len(hidden)} findings on objects not shown ({counts(hidden)}).")
    out += [f"- Shortened to fit --max-tokens {opts.max_tokens}: {what}." for what in shortened]
    out.append("- dbsight doesn't see queries, application code, row values, triggers, functions, "
               "permissions or replica traffic. Ask before assuming what the application does.")
    out.append("")
    return out


def _tagged(f) -> str:
    """"carts(user_id) F-6tkm3": what it's about, then the id to refer to it by."""
    return f"{f.label.replace('`', '')} {f.id}" if f.id else f.label


# --------------------------------------------------------------------------- #
# Document
# --------------------------------------------------------------------------- #


def _render(report: Report, opts: ContextOptions, drop: set[str], shortened: list[str],
            collapsed: frozenset[str] = frozenset()) -> str:
    s = report.schema
    scope = _scope(report, opts)
    shown_ids = {t.id for t in scope.tables} | {v.id for v in scope.views}
    findings = [f for f in report.findings if not opts.focus or shown_ids & set(f.tables or [f.table])]
    hidden = [f for f in report.findings if f not in findings]
    name = _Namer([t.id for t in s.tables] + [v.id for v in s.views])

    nv = sum(1 for v in s.views if not v.materialized)
    nm = len(s.views) - nv
    views = (f" · {nv} views" if nv else "") + (f" · {nm} materialized views" if nm else "")
    head = [
        f"# Database context: {s.database or 'database'} ({s.dialect})",
        "",
        f"Generated by dbsight {__version__}" + (f" from a {opts.source}" if opts.source else "") + ". "
        f"{len(s.tables)} tables{views} · {len(report.findings)} findings"
        + (f" · names without a schema are in {name.single}" if name.several
           else f" · schema {name.single}" if name.single else "") + ".",
        "Legend: `!` NOT NULL · PK primary key · `→t.c` foreign key · `~→t.c` relation inferred from the "
        "column name (no constraint) · idx: the other indexes (uniq = unique, where = partial) · "
        "(rows, size on disk, reads since the statistics reset) · F-xxxxx = stable finding id, "
        "the same on every run for the same problem.",
        "",
    ]
    out = head
    out += _caveats(report, scope, findings, hidden, opts, shortened, name)
    out += _schema_section(report, scope, name, opts.full, drop, set(collapsed))
    out += _findings_section(report, findings, drop, name)
    return "\n".join(out).rstrip("\n") + "\n"


def _collapse_order(report: Report) -> list[str]:
    """Tables whose columns go first when nothing else is left to drop: those without
    findings before those with, then the least read, smallest ones."""
    with_findings = {t for f in report.findings for t in f.tables}
    return [t.id for t in sorted(report.schema.tables, key=lambda t: (
        t.id in with_findings, t.reads or 0, t.row_count or 0, t.total_bytes or 0, t.id))]


def to_context(report: Report, opts: ContextOptions | None = None) -> str:
    """The context document. With ``max_tokens``, detail is dropped step by step
    (SHORTEN_STEPS, then columns table by table) until it fits; the caveats say what
    was dropped."""
    opts = opts or ContextOptions()
    drop: set[str] = set()
    shortened: list[str] = []
    text = _render(report, opts, drop, shortened)
    budget = opts.max_tokens
    if not budget:
        return text
    for step, what in SHORTEN_STEPS:
        if estimate_tokens(text) <= budget:
            return text
        drop.add(step)
        shortened.append(what)
        text = _render(report, opts, drop, shortened)
    if estimate_tokens(text) <= budget:
        return text
    order = _collapse_order(report)
    total = len(order)

    def attempt(n: int, over: int | None = None) -> str:
        notes = shortened + [COLLAPSE_NOTE.format(n=n, total=total)]
        if over:
            notes.append(f"still ~{over:,} tokens; use --focus to send part of the database")
        return _render(report, opts, drop, notes, frozenset(order[:n]))

    lo, hi = 1, total  # smallest number of collapsed tables that fits
    while lo < hi:
        mid = (lo + hi) // 2
        if estimate_tokens(attempt(mid)) <= budget:
            hi = mid
        else:
            lo = mid + 1
    text = attempt(lo)
    if estimate_tokens(text) > budget:
        text = attempt(total, over=estimate_tokens(attempt(total)))
    return text
