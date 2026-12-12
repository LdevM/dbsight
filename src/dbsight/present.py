"""How findings are laid out in text and Markdown reports, shared by ``report`` and ``diff``.

Nothing here decides *what* is found (see analysis.py), only how it is shown:
grouping, folding repeated findings of one rule into a single block, the
"start here" list and the filters that hide findings from view (they stay counted).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from .analysis import RULE_NAMES, SEVERITIES, Finding, Report, is_destructive

GROUP_BY = ("severity", "rule", "table")
FOLD_MIN = 2  # a rule firing this many times in a group is shown as one block
DEFAULT_TOP = 5
TOP_PER_RULE = 2  # so the top isn't five findings of the same rule
SCHEMA_WIDE = ("circular-dependency", "isolated-cluster")  # about several tables at once
SCHEMA_GROUP = "(several tables)"
ALL = "all"


@dataclass
class ReportOptions:
    """Layout options of text and Markdown reports (JSON always holds everything)."""

    group_by: str = "severity"
    top: int = DEFAULT_TOP
    explain: tuple[str, ...] = ()  # rules whose explanation and SQL fix the text report shows; "all"
    min_severity: str | None = None
    fold: bool = True

    def explains(self, rule: str) -> bool:
        return ALL in self.explain or rule in self.explain


def parse_explain(values: Iterable[str]) -> tuple[str, ...]:
    """``--explain a,b --explain c`` -> ("a", "b", "c"); raises ValueError on an unknown rule."""
    rules: list[str] = []
    for value in values:
        for rule in (r.strip() for r in value.split(",")):
            if not rule:
                continue
            if rule != ALL and rule not in RULE_NAMES:
                raise ValueError(rule)
            if rule not in rules:
                rules.append(rule)
    return tuple(rules)


def with_id(label: str, f: Finding) -> str:
    """"orders(user_id) (F-7k2mq)": a label people (and assistants) can refer to."""
    return f"{label} ({f.id})" if f.id else label


def sev_rank(severity: str) -> int:
    return SEVERITIES.index(severity)


# --------------------------------------------------------------------------- #
# Filtering
# --------------------------------------------------------------------------- #


def visible(findings: list[Finding], min_severity: str | None) -> tuple[list[Finding], list[Finding]]:
    """Split into (shown, hidden by --min-severity)."""
    if not min_severity:
        return findings, []
    limit = sev_rank(min_severity)
    return ([f for f in findings if sev_rank(f.severity) <= limit],
            [f for f in findings if sev_rank(f.severity) > limit])


def counts(findings: Iterable[Finding]) -> str:
    """"5 low · 2 info"."""
    n = {s: 0 for s in SEVERITIES}
    for f in findings:
        n[f.severity] += 1
    return " · ".join(f"{n[s]} {s}" for s in SEVERITIES if n[s])


# --------------------------------------------------------------------------- #
# Grouping and folding
# --------------------------------------------------------------------------- #


@dataclass
class Block:
    """Findings shown together: one finding on its own, or several of one rule folded."""

    rule: str
    findings: list[Finding]
    folded: bool

    @property
    def severity(self) -> str:
        return min((f.severity for f in self.findings), key=sev_rank)


@dataclass
class Group:
    key: str  # a severity, a rule or a table
    findings: list[Finding] = field(default_factory=list)
    blocks: list[Block] = field(default_factory=list)


def _by_rule(findings: list[Finding], fold: bool) -> list[Block]:
    """Blocks in first-seen order; a rule seen FOLD_MIN+ times becomes one folded block."""
    seen: dict[str, list[Finding]] = {}
    for f in findings:
        seen.setdefault(f.rule, []).append(f)
    blocks = []
    for rule, fs in seen.items():
        if fold and len(fs) >= FOLD_MIN:
            blocks.append(Block(rule, fs, True))
        else:
            blocks += [Block(rule, [f], False) for f in fs]
    return blocks


def table_key(f: Finding) -> str:
    return SCHEMA_GROUP if f.rule in SCHEMA_WIDE or not f.table else f.table


def group(findings: list[Finding], opts: ReportOptions) -> list[Group]:
    """Findings (already sorted by severity, rule, table) in display order."""
    groups: dict[str, Group] = {}
    if opts.group_by == "rule":
        for f in findings:
            groups.setdefault(f.rule, Group(f.rule)).findings.append(f)
        out = sorted(groups.values(), key=lambda g: (min(sev_rank(f.severity) for f in g.findings),
                                                     -len(g.findings), g.key))
        for g in out:
            g.blocks = _by_rule(g.findings, opts.fold)
        return out
    if opts.group_by == "table":
        for f in findings:
            groups.setdefault(table_key(f), Group(table_key(f))).findings.append(f)
        out = sorted(groups.values(), key=lambda g: (g.key == SCHEMA_GROUP,
                                                     min(sev_rank(f.severity) for f in g.findings),
                                                     -len(g.findings), g.key))
        for g in out:
            g.blocks = [Block(f.rule, [f], False) for f in g.findings]  # explained once at the end
        return out
    for f in findings:
        groups.setdefault(f.severity, Group(f.severity)).findings.append(f)
    out = [groups[s] for s in SEVERITIES if s in groups]
    for g in out:
        g.blocks = _by_rule(g.findings, opts.fold)
    return out


# --------------------------------------------------------------------------- #
# SQL scripts
# --------------------------------------------------------------------------- #


def all_fixed(findings: list[Finding]) -> bool:
    """When every finding has a fix, the script is the list: each fix carries its facts."""
    return all(f.suggestion for f in findings)


def sql_script(findings: Iterable[Finding], annotate: bool = False) -> str | None:
    """The fixes of several findings as one script. A comment every fix starts with
    (e.g. "-- after confirming no code uses it:") is said once, at the top.
    ``annotate`` ends each fix with its finding's id and facts as a comment."""
    fixes = []
    for f in findings:
        if not f.suggestion:
            continue
        lines = f.suggestion.splitlines()
        if annotate:
            note = ": ".join(x for x in (f.id, (f.facts or "").replace("`", "")) if x)
            if note:
                lines[-1] += "  -- " + note
        fixes.append(lines)
    if not fixes:
        return None
    head: list[str] = []
    while (len(fixes) > 1 and all(len(fx) > 1 for fx in fixes) and fixes[0][0].startswith("--")
           and all(fx[0] == fixes[0][0] for fx in fixes)):
        head.append(fixes[0][0])
        fixes = [fx[1:] for fx in fixes]
    return "\n".join(head + [line for fx in fixes for line in fx])


# --------------------------------------------------------------------------- #
# Start here
# --------------------------------------------------------------------------- #


def _impact(report: Report, f: Finding) -> tuple[int, ...]:
    """Size on disk, rows and reads of the table the finding is about, then the biggest
    of its other tables (the referenced table of a foreign key, say)."""
    objs = {t.id: t for t in report.schema.tables} | {v.id: v for v in report.schema.views}

    def stats(ids: Iterable[str | None]) -> tuple[int, int, int]:
        found = [objs[i] for i in ids if i in objs]
        return (max((o.total_bytes or 0 for o in found), default=0),
                max((o.row_count or 0 for o in found), default=0),
                max((o.reads or 0 for o in found), default=0))

    return stats([f.table]) + stats(t for t in f.tables if t != f.table)


def top_actions(report: Report, findings: list[Finding], n: int) -> list[Finding]:
    """The ``n`` findings to fix first, as a suggestion: worst severity, then those with
    a SQL fix, then the biggest / most read tables. Info findings and fixes that drop
    something are left out; at most TOP_PER_RULE per rule. Empty when the report is
    short enough to read whole."""
    if n <= 0 or len(findings) <= n:
        return []
    candidates = [f for f in findings if f.severity != "info" and not is_destructive(f)]
    candidates.sort(key=lambda f: (sev_rank(f.severity), f.suggestion is None,
                                   tuple(-x for x in _impact(report, f))))
    out: list[Finding] = []
    per_rule: dict[str, int] = {}
    for f in candidates:
        if per_rule.get(f.rule, 0) < TOP_PER_RULE:
            out.append(f)
            per_rule[f.rule] = per_rule.get(f.rule, 0) + 1
        if len(out) == n:
            break
    return out
