"""Compare two schemas: what a migration added, removed or changed, and which
findings it introduced or resolved.

Everything here works on :class:`Schema` objects, so the two sides can come
from snapshots, live databases or SQLite files in any combination.

Foreign keys and indexes are matched by what they do (columns, referenced
table, uniqueness, predicate...), not by name, so a renamed constraint shows
up as a rename instead of a drop plus a create. Tables and columns are matched
by name: a renamed column shows up as removed + added, because guessing
renames would be wrong too often.
"""

from __future__ import annotations

import copy
import difflib
import fnmatch
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Any

from .analysis import (
    RULES,
    SEVERITIES,
    AcceptedFinding,
    Finding,
    Ignore,
    IgnoredFinding,
    Report,
    Thresholds,
    analyze,
    apply_baseline,
    rule_docs,
    rule_name,
)
from .baseline import Baseline
from .model import Column, ForeignKey, Index, Schema, Table, View

# Rules whose findings follow traffic and row counts, not the schema. They only
# take part in a diff when statistics are kept (``with_stats=True``).
STATS_RULES = ("unused-index", "unread-table", "unread-materialized-view", "empty-table")
VIEW_OBJECTS = ("view", "materialized view")


@dataclass
class Change:
    kind: str  # "added", "removed" or "changed"
    # "table", "column", "primary key", "foreign key", "index", "view" or "materialized view"
    object: str
    table: str  # the table id, or the view id for view changes
    name: str | None  # column, constraint or index name (None for tables, views and primary keys)
    detail: str  # human-readable description of the object or of what changed
    before: Any = None
    after: Any = None


@dataclass
class SchemaDiff:
    old: Report
    new: Report
    changes: list[Change]
    new_findings: list[Finding]
    resolved_findings: list[Finding]
    old_label: str = "old"
    new_label: str = "new"
    notes: list[str] = field(default_factory=list)
    ignored_findings: list[IgnoredFinding] = field(default_factory=list)  # new ones an ignore hid
    config: str | None = None
    accepted_findings: list[AcceptedFinding] = field(default_factory=list)  # new ones the baseline accepts
    baseline: str | None = None

    def tables(self, kind: str) -> list[str]:
        if kind == "changed":
            touched = {c.table for c in self.changes if c.object not in ("table", *VIEW_OBJECTS)}
            return sorted(touched)
        return sorted(c.table for c in self.changes if c.object == "table" and c.kind == kind)

    def views(self, kind: str) -> list[str]:
        return sorted(c.table for c in self.changes if c.object in VIEW_OBJECTS and c.kind == kind)

    def summary(self) -> dict:
        by_sev = {s: 0 for s in SEVERITIES}
        for f in self.new_findings:
            by_sev[f.severity] += 1
        return {
            "tables_added": len(self.tables("added")),
            "tables_removed": len(self.tables("removed")),
            "tables_changed": len(self.tables("changed")),
            "views_added": len(self.views("added")),
            "views_removed": len(self.views("removed")),
            "views_changed": len(self.views("changed")),
            "changes": len(self.changes),
            "new_findings": len(self.new_findings),
            "new_findings_by_severity": by_sev,
            "resolved_findings": len(self.resolved_findings),
            "ignored_new_findings": len(self.ignored_findings),
            **({"accepted_new_findings": len(self.accepted_findings)} if self.baseline else {}),
        }

    def to_dict(self) -> dict:
        def side(label: str, schema: Schema) -> dict:
            return {"label": label, "dialect": schema.dialect, "database": schema.database,
                    "tables": len(schema.tables)}

        return {
            "format": "dbsight-diff",
            "version": 1,
            "old": side(self.old_label, self.old.schema),
            "new": side(self.new_label, self.new.schema),
            "summary": self.summary(),
            "changes": [asdict(c) for c in self.changes],
            "new_findings": [asdict(f) for f in self.new_findings],
            "resolved_findings": [asdict(f) for f in self.resolved_findings],
            "ignored_new_findings": [i.to_dict() for i in self.ignored_findings],
            "accepted_new_findings": [a.to_dict() for a in self.accepted_findings],
            "rules": rule_docs(self.new_findings + self.resolved_findings
                               + [i.finding for i in self.ignored_findings]
                               + [a.finding for a in self.accepted_findings]),
            "notes": self.notes,
            "config": self.config,
            "baseline": self.baseline,
        }


# --------------------------------------------------------------------------- #
# Preparing the two sides
# --------------------------------------------------------------------------- #


def strip_stats(schema: Schema) -> Schema:
    """A copy of ``schema`` without row counts, usage counters or sizes."""
    s = copy.deepcopy(schema)
    s.stats_days = None
    for t in s.tables:
        t.row_count = t.activity = t.reads = t.total_bytes = t.index_bytes = None
        for ix in t.indexes:
            ix.scans = ix.size_bytes = None
    for v in s.views:
        v.row_count = v.reads = v.total_bytes = v.index_bytes = None
        for ix in v.indexes:
            ix.scans = ix.size_bytes = None
    return s


def without_views(schema: Schema) -> Schema:
    """A copy of ``schema`` as if it had been read with ``--no-views``."""
    s = copy.copy(schema)
    s.views, s.views_included = [], False
    return s


def exclude_tables(schema: Schema, patterns: Iterable[str]) -> Schema:
    """Drop tables and views whose name matches one of the globs (as ``--exclude`` does
    when introspecting), so a snapshot and a live database are filtered the same way."""
    patterns = list(patterns)
    if not patterns:
        return schema
    s = copy.copy(schema)
    s.tables = [t for t in schema.tables if not any(fnmatch.fnmatch(t.name, p) for p in patterns)]
    s.views = [v for v in schema.views if not any(fnmatch.fnmatch(v.name, p) for p in patterns)]
    return s


# --------------------------------------------------------------------------- #
# Schema changes
# --------------------------------------------------------------------------- #


def _ws(s: str | None) -> str | None:
    return None if s is None else " ".join(s.split())


def _type(t: str) -> str:
    return " ".join(t.split()).lower()


def _rule(action: str | None) -> str:
    return (action or "NO ACTION").upper()


def describe_column(c: Column) -> str:
    """Type and constraints, e.g. ``TEXT NOT NULL DEFAULT 'x'`` (without the name)."""
    out = c.type
    if not c.nullable:
        out += " NOT NULL"
    if c.default is not None:
        out += f" DEFAULT {c.default}"
    return out


def describe_fk(fk: ForeignKey) -> str:
    out = f"({', '.join(fk.columns)}) → {fk.ref_table}({', '.join(fk.ref_columns)})"
    if _rule(fk.on_delete) != "NO ACTION":
        out += f" ON DELETE {_rule(fk.on_delete)}"
    if _rule(fk.on_update) != "NO ACTION":
        out += f" ON UPDATE {_rule(fk.on_update)}"
    return out


def describe_index(ix: Index) -> str:
    out = ("UNIQUE " if ix.unique else "") + f"({', '.join(ix.columns)})"
    if not ix.is_plain_btree:
        out += f" USING {ix.method}"
    if ix.include:
        out += f" INCLUDE ({', '.join(ix.include)})"
    if ix.where:
        out += f" WHERE {_ws(ix.where)}"
    return out


def _fk_key(fk: ForeignKey) -> tuple:
    return (tuple(fk.columns), fk.ref_table, tuple(fk.ref_columns))


def _ix_key(ix: Index) -> tuple:
    return (tuple(ix.columns), ix.unique, _ws(ix.where), ix.method if not ix.is_plain_btree else None,
            tuple(ix.include))


def _pair(old: list, new: list, key) -> tuple[list[tuple], list, list]:
    """Match items of ``old`` and ``new`` by ``key`` first, then leftovers by name.
    Returns (pairs, removed, added)."""
    pairs, removed, added = [], [], list(new)
    for o in old:
        match = next((n for n in added if key(n) == key(o)), None)
        if match is None:
            removed.append(o)
        else:
            added.remove(match)
            pairs.append((o, match))
    for o in list(removed):
        if o.name is None:
            continue
        match = next((n for n in added if n.name == o.name), None)
        if match is not None:
            removed.remove(o)
            added.remove(match)
            pairs.append((o, match))
    return pairs, removed, added


def _table_summary(t: Table) -> str:
    def n(count: int, one: str, many: str) -> str:
        return f"{count} {one if count == 1 else many}"

    parts = [n(len(t.columns), "column", "columns")]
    if t.foreign_keys:
        parts.append(n(len(t.foreign_keys), "foreign key", "foreign keys"))
    if t.indexes:
        parts.append(n(len(t.indexes), "index", "indexes"))
    return ", ".join(parts)


def _column_changes(tid: str, a: Table, b: Table) -> Iterable[Change]:
    new_cols = {c.name: c for c in b.columns}
    old_cols = {c.name: c for c in a.columns}
    for c in a.columns:
        if c.name not in new_cols:
            yield Change("removed", "column", tid, c.name, describe_column(c), before=asdict(c))
    for c in b.columns:
        if c.name not in old_cols:
            yield Change("added", "column", tid, c.name, describe_column(c), after=asdict(c))
            continue
        o = old_cols[c.name]
        what = []
        if _type(o.type) != _type(c.type):
            what.append(f"type {o.type} → {c.type}")
        if o.nullable != c.nullable:
            what.append("NULL → NOT NULL" if not c.nullable else "NOT NULL → NULL")
        if _ws(o.default) != _ws(c.default):
            what.append(f"default {o.default if o.default is not None else 'none'} → "
                        f"{c.default if c.default is not None else 'none'}")
        if what:
            yield Change("changed", "column", tid, c.name, "; ".join(what), before=asdict(o), after=asdict(c))


def _table_changes(a: Table, b: Table) -> Iterable[Change]:
    tid = b.id
    yield from _column_changes(tid, a, b)

    if a.primary_key != b.primary_key:
        if not a.primary_key:
            yield Change("added", "primary key", tid, None, f"({', '.join(b.primary_key)})", after=b.primary_key)
        elif not b.primary_key:
            yield Change("removed", "primary key", tid, None, f"({', '.join(a.primary_key)})", before=a.primary_key)
        else:
            yield Change("changed", "primary key", tid, None,
                         f"({', '.join(a.primary_key)}) → ({', '.join(b.primary_key)})",
                         before=a.primary_key, after=b.primary_key)

    pairs, removed, added = _pair(a.foreign_keys, b.foreign_keys, _fk_key)
    for fk in removed:
        yield Change("removed", "foreign key", tid, fk.name, describe_fk(fk), before=asdict(fk))
    for fk in added:
        yield Change("added", "foreign key", tid, fk.name, describe_fk(fk), after=asdict(fk))
    for o, n in pairs:
        what = []
        if _fk_key(o) != _fk_key(n):
            what.append(f"{describe_fk(o)} → {describe_fk(n)}")
        else:
            if _rule(o.on_delete) != _rule(n.on_delete):
                what.append(f"ON DELETE {_rule(o.on_delete)} → {_rule(n.on_delete)}")
            if _rule(o.on_update) != _rule(n.on_update):
                what.append(f"ON UPDATE {_rule(o.on_update)} → {_rule(n.on_update)}")
        if o.name != n.name and o.name and n.name:
            what.insert(0, f"renamed {o.name} → {n.name}")
        if what:
            yield Change("changed", "foreign key", tid, n.name or o.name, "; ".join(what),
                         before=asdict(o), after=asdict(n))

    pairs, removed, added = _pair(a.indexes, b.indexes, _ix_key)
    for ix in removed:
        yield Change("removed", "index", tid, ix.name, describe_index(ix), before=_ix_dict(ix))
    for ix in added:
        yield Change("added", "index", tid, ix.name, describe_index(ix), after=_ix_dict(ix))
    for o, n in pairs:
        what = []
        if _ix_key(o) != _ix_key(n):
            what.append(f"{describe_index(o)} → {describe_index(n)}")
        if o.name != n.name and o.name and n.name:
            what.insert(0, f"renamed {o.name} → {n.name}")
        if what:
            yield Change("changed", "index", tid, n.name or o.name, "; ".join(what),
                         before=_ix_dict(o), after=_ix_dict(n))


def _ix_dict(ix: Index) -> dict:
    d = asdict(ix)
    d.pop("scans")
    d.pop("size_bytes")
    return d


def _view_summary(v: View) -> str:
    n = len(v.columns)
    out = f"{n} {'column' if n == 1 else 'columns'}"
    if v.depends_on:
        out += f", reads {', '.join(v.depends_on)}"
    return out


def definition_diff(before: str | None, after: str | None) -> list[str]:
    """Unified diff lines between two view definitions."""
    return list(difflib.unified_diff((before or "").splitlines(), (after or "").splitlines(),
                                     "before", "after", lineterm="", n=1))[2:]


def diff_views(old: Schema, new: Schema) -> list[Change]:
    """Views added, removed, or whose definition or kind changed. Definitions are
    compared with whitespace normalized; column changes follow from the definition."""
    old_v = {v.id: v for v in old.views}
    new_v = {v.id: v for v in new.views}
    changes: list[Change] = []
    for vid in sorted(old_v.keys() | new_v.keys()):
        a, b = old_v.get(vid), new_v.get(vid)
        if a is None:
            changes.append(Change("added", b.kind, vid, None, _view_summary(b), after=b.definition))
        elif b is None:
            changes.append(Change("removed", a.kind, vid, None, _view_summary(a), before=a.definition))
        else:
            what = []
            if a.materialized != b.materialized:
                what.append(f"{a.kind} → {b.kind}")
            if _ws(a.definition) != _ws(b.definition):
                what.append("definition changed")
            if what:
                changes.append(Change("changed", b.kind, vid, None, "; ".join(what),
                                      before=a.definition, after=b.definition))
    return changes


def diff_schemas(old: Schema, new: Schema) -> list[Change]:
    """Structural changes from ``old`` to ``new``, grouped by table (sorted by id),
    then view changes when both sides were read with views."""
    old_t = {t.id: t for t in old.tables}
    new_t = {t.id: t for t in new.tables}
    changes: list[Change] = []
    for tid in sorted(old_t.keys() | new_t.keys()):
        a, b = old_t.get(tid), new_t.get(tid)
        if a is None:
            changes.append(Change("added", "table", tid, None, _table_summary(b)))
        elif b is None:
            changes.append(Change("removed", "table", tid, None, _table_summary(a)))
        else:
            changes.extend(_table_changes(a, b))
    if old.views_included and new.views_included:
        changes.extend(diff_views(old, new))
    return changes


# --------------------------------------------------------------------------- #
# Findings
# --------------------------------------------------------------------------- #


def _mask_numbers(title: str) -> str:
    """Mask numbers outside backticks, so "hub with 8 relationships" and "hub with 9
    relationships" count as the same finding while `log_2023` and `log_2024` don't."""
    parts = title.split("`")
    for i in range(0, len(parts), 2):  # even parts are outside backticks
        parts[i] = re.sub(r"\d[\d,.]*", "#", parts[i])
    return "`".join(parts)


def finding_key(f: Finding) -> tuple:
    return (f.rule, f.severity, f.table, _mask_numbers(f.title))


def diff_findings(old: list[Finding], new: list[Finding]) -> tuple[list[Finding], list[Finding]]:
    """Return (new findings, resolved findings)."""
    def minus(xs: list[Finding], ys: list[Finding]) -> list[Finding]:
        pool: dict[tuple, int] = {}
        for y in ys:
            pool[finding_key(y)] = pool.get(finding_key(y), 0) + 1
        out = []
        for x in xs:
            k = finding_key(x)
            if pool.get(k):
                pool[k] -= 1
            else:
                out.append(x)
        return out

    return minus(new, old), minus(old, new)


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def diff(old: Schema, new: Schema, ignore: Iterable[str | Ignore] = (), with_stats: bool = False,
         old_label: str = "old", new_label: str = "new", thresholds: Thresholds | None = None,
         config: str | None = None, baseline: Baseline | None = None) -> SchemaDiff:
    """Compare two schemas: structural changes plus new and resolved findings.

    Without ``with_stats``, row counts, usage counters and sizes are dropped from
    both sides first: they change with traffic, not with migrations, and a fresh
    CI database would otherwise make every new table look empty and unused.

    A new finding the ``baseline`` already accepts is listed as accepted, not new.
    """
    ignore = list(ignore)
    rules = RULES
    notes = []
    if old.views_included != new.views_included:
        side = "old" if not old.views_included else "new"
        notes.append(f"views were not compared: the {side} schema has no view information "
                     "(a snapshot from an older dbsight, or read with --no-views)")
        # Views change findings too (a table a view reads isn't an orphan): leave them
        # out of both sides, or the diff would report findings resolved by nothing.
        old, new = without_views(old), without_views(new)
    if not with_stats:
        old, new = strip_stats(old), strip_stats(new)
        rules = [r for r in RULES if rule_name(r) not in STATS_RULES]  # not run at all, not "ignored"
    # The same config on both sides: thresholds are the project's, not the snapshot's.
    old_report = analyze(old, rules, ignore=ignore, thresholds=thresholds)
    new_report = analyze(new, rules, ignore=ignore, thresholds=thresholds)
    added, resolved = diff_findings(old_report.findings, new_report.findings)
    hidden, _ = diff_findings([i.finding for i in old_report.ignored], [i.finding for i in new_report.ignored])
    hidden_ids = {id(f) for f in hidden}
    ignored = [i for i in new_report.ignored if id(i.finding) in hidden_ids]
    accepted = []
    if baseline is not None:
        added, accepted, _ = apply_baseline(baseline, added)
    if old.dialect != new.dialect:
        notes.append(f"comparing {old.dialect} with {new.dialect}: column types and defaults are "
                     "written differently by each database, so many columns will show as changed")
    return SchemaDiff(old_report, new_report, diff_schemas(old, new), added, resolved,
                      old_label, new_label, notes, ignored, config, accepted,
                      baseline.label if baseline is not None else None)
