"""Output formats: interactive HTML, Markdown, Mermaid, Graphviz DOT, JSON and
a plain-text terminal report."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from importlib import resources
from typing import TYPE_CHECKING

from . import REPO_URL, __version__
from .analysis import SEVERITIES, Finding, IgnoredFinding, Report
from .diff import VIEW_OBJECTS, _ws, definition_diff

if TYPE_CHECKING:
    from .diff import Change, SchemaDiff

VENDOR_FILES = ["cytoscape.min.js", "layout-base.js", "cose-base.js", "cytoscape-fcose.js"]


def _static(name: str) -> str:
    return resources.files("dbsight").joinpath("static", name).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# HTML
# --------------------------------------------------------------------------- #


def html_payload(report: Report) -> dict:
    orphans = set(report.orphans)
    tables = []
    for t in report.schema.tables:
        d = asdict(t)
        d["id"] = t.id
        d["kind"] = "table"
        d["degree"] = report.degree.get(t.id, 0)
        d["orphan"] = t.id in orphans
        tables.append(d)
    views = []
    for v in report.schema.views:
        d = asdict(v)
        d["id"] = v.id
        d["kind"] = v.kind
        views.append(d)
    return {
        "meta": {
            "database": report.schema.database,
            "dialect": report.schema.dialect,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "version": __version__,
            "repo": REPO_URL,
            "notes": report.schema.notes,
            "config": report.config,
        },
        "summary": report.summary(),
        "tables": tables,
        "views": views,
        "edges": [asdict(e) for e in report.edges],
        "findings": [asdict(f) for f in report.findings],
        "ignored": [i.to_dict() for i in report.ignored],
    }


def to_html(report: Report) -> str:
    """A single self-contained HTML file (works offline, no server needed)."""
    data = json.dumps(html_payload(report), ensure_ascii=False)
    # Never let data close the <script> tag it lives in.
    data = data.replace("</", "<\\/").replace("<!--", "<\\!--")
    vendor = "\n".join(_static(f"vendor/{f}") for f in VENDOR_FILES)
    vendor = vendor.replace("</script", "<\\/script")
    title = f"dbsight · {report.schema.database or 'schema'}"
    html = _static("template.html")
    # Placeholders are replaced in a single pass so injected content is never re-scanned.
    subs = {"__TITLE__": _html_escape(title), "__VENDOR__": vendor, "__DATA__": data}
    return re.sub("__TITLE__|__VENDOR__|__DATA__", lambda m: subs[m.group(0)], html)


def _html_escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# --------------------------------------------------------------------------- #
# Diagram formats
# --------------------------------------------------------------------------- #


def _mermaid_id(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", name)


def _mermaid_type(t: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", t.split("(")[0].strip()) or "unknown"


def to_mermaid(report: Report, include_inferred: bool = True, columns: bool = True) -> str:
    """Mermaid ``erDiagram``; renders natively in GitHub Markdown. ER diagrams have no
    notion of views: they are entities whose links are dotted and labeled "view reads"."""
    lines = ["erDiagram"]
    for v in report.schema.views:
        vid = _mermaid_id(v.id)
        lines.append(f"    %% {v.kind}")
        if not columns:
            lines.append(f"    {vid}")
            continue
        lines.append(f"    {vid} {{")
        lines += [f"        {_mermaid_type(c.type)} {_mermaid_id(c.name)}" for c in v.columns]
        lines.append("    }")
    for t in report.schema.tables:
        tid = _mermaid_id(t.id)
        if not columns:
            lines.append(f"    {tid}")
            continue
        fk_cols = {c for fk in t.foreign_keys for c in fk.columns}
        lines.append(f"    {tid} {{")
        for c in t.columns:
            keys = ",".join(k for k, on in (("PK", c.primary_key), ("FK", c.name in fk_cols)) if on)
            lines.append(f"        {_mermaid_type(c.type)} {_mermaid_id(c.name)}{(' ' + keys) if keys else ''}")
        lines.append("    }")
    for e in report.edges:
        if e.kind == "inferred" and not include_inferred:
            continue
        if e.kind == "view":
            label = "materialized view reads" if report.schema.view(e.source).materialized else "view reads"
            lines.append(f'    {_mermaid_id(e.target)} ||..o{{ {_mermaid_id(e.source)} : "{label}"')
            continue
        src_t = report.schema.table(e.source)
        nullable = any(src_t.column(c) and src_t.column(c).nullable for c in e.columns) if src_t else True
        left = "|o" if nullable else "||"
        link = ".." if e.kind == "inferred" else "--"
        label = ", ".join(e.columns) + (" (inferred)" if e.kind == "inferred" else "")
        lines.append(f'    {_mermaid_id(e.target)} {left}{link}o{{ {_mermaid_id(e.source)} : "{label}"')
    return "\n".join(lines) + "\n"


def to_dot(report: Report, include_inferred: bool = True) -> str:
    """Graphviz DOT. Render with: ``dot -Tsvg schema.dot -o schema.svg``."""
    def q(s: str) -> str:
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'

    lines = [
        "digraph dbsight {",
        '  graph [rankdir=LR, bgcolor="#0d1117", fontname="Helvetica", overlap=false, splines=true];',
        '  node [shape=box, style="rounded,filled", fillcolor="#2f81f7", color="#79b8ff", '
        'fontcolor="white", fontname="Helvetica"];',
        '  edge [color="#6e7b8b", fontcolor="#8b98a8", fontsize=9, fontname="Helvetica"];',
    ]
    for t in report.schema.tables:
        attrs = ""
        if report.degree.get(t.id, 0) == 0:
            attrs = ' [fillcolor="#f85149", color="#ffa198"]'
        lines.append(f"  {q(t.id)}{attrs};")
    for v in report.schema.views:
        style = "filled,bold" if v.materialized else "filled"
        lines.append(f'  {q(v.id)} [shape=hexagon, style="{style}", fillcolor="#8957e5", color="#d2a8ff"];')
    for e in report.edges:
        if e.kind == "view":
            lines.append(f'  {q(e.source)} -> {q(e.target)} [style=dotted, color="#a371f7"];')
            continue
        if e.kind == "inferred":
            if not include_inferred:
                continue
            style = ', style=dashed, color="#d29922"'
        else:
            style = ""
        lines.append(f"  {q(e.source)} -> {q(e.target)} [label={q(', '.join(e.columns))}{style}];")
    lines.append("}")
    return "\n".join(lines) + "\n"


def to_json(report: Report) -> str:
    return json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n"


# --------------------------------------------------------------------------- #
# Reports
# --------------------------------------------------------------------------- #

_ICON = {"high": "🔴", "medium": "🟠", "low": "🟡", "info": "🔵"}


def to_markdown(report: Report) -> str:
    s = report.summary()
    out = [
        f"# dbsight report: {report.schema.database or 'schema'}",
        "",
        "| Tables | Relations | Inferred | Orphans | Clusters | 🔴 High | 🟠 Medium | 🟡 Low | 🔵 Info |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        f"| {s['tables']} | {s['relations']} | {s['inferred_relations']} | {s['orphans']} | {s['clusters']} "
        f"| {s['findings']['high']} | {s['findings']['medium']} | {s['findings']['low']} | {s['findings']['info']} |",
        "",
    ]
    if "views" in s:
        # after the blank line: a text line right below a Markdown table becomes one of its rows
        out += [f"Views: {_views_count(s).removeprefix(' · ')} "
                f"({s['view_dependencies']} dependencies on tables and views).", ""]
    for sev in SEVERITIES:
        fs = [f for f in report.findings if f.severity == sev]
        if not fs:
            continue
        out += [f"## {_ICON[sev]} {sev.capitalize()} ({len(fs)})", ""]
        for f in fs:
            out += [f"### {f.title}", "", f"`{f.rule}` · {f.detail}", ""]
            if f.suggestion:
                out += ["```sql", f.suggestion, "```", ""]
    if not report.findings:
        out += ["No issues found. ✨", ""]
    out += _md_ignored(report.ignored, report.config)
    return "\n".join(out).rstrip("\n") + "\n"


# --------------------------------------------------------------------------- #
# Ignored findings: always shown, so a hidden problem isn't a forgotten one
# --------------------------------------------------------------------------- #


def _ignored_counts(ignored: list[IgnoredFinding]) -> str:
    """Like "2 no-primary-key, 1 inferred-relation"."""
    counts: dict[str, int] = {}
    for i in ignored:
        counts[i.finding.rule] = counts.get(i.finding.rule, 0) + 1
    return ", ".join(f"{n} {rule}" for rule, n in sorted(counts.items(), key=lambda x: (-x[1], x[0])))


def _ignored_by(ignored: list[IgnoredFinding], config: str | None) -> str:
    sources = []
    if any(i.source != "cli" for i in ignored):
        sources.append(config or "config")
    if any(i.source == "cli" for i in ignored):
        sources.append("--ignore")
    return " and ".join(sources)


def _ignored_note(i: IgnoredFinding, config: str | None) -> str:
    by = "--ignore" if i.source == "cli" else (config or i.source)
    return f"{i.reason} ({by})" if i.reason else by


def _md_ignored(ignored: list[IgnoredFinding], config: str | None, title: str = "Ignored") -> list[str]:
    if not ignored:
        return []
    out = [f"<details><summary>🙈 {title} ({len(ignored)}): {_ignored_counts(ignored)}, "
           f"by {_html_escape(_ignored_by(ignored, config))}</summary>", ""]
    out += [f"- {_ICON[i.finding.severity]} {i.finding.title} · `{i.finding.rule}` · "
            f"{_ignored_note(i, config)}" for i in ignored]
    return out + ["", "</details>", ""]


def _text_ignored(ignored: list[IgnoredFinding], config: str | None, st, verbose: bool,
                  indent: str = "  ", what: str = "findings") -> list[str]:
    if not ignored:
        return []
    noun = what if len(ignored) != 1 else what.removesuffix("s")
    lines = [indent + st(f"Ignored: {len(ignored)} {noun} hidden by {_ignored_by(ignored, config)} "
                         f"({_ignored_counts(ignored)})", "35")]
    if verbose:
        for i in ignored:
            title = re.sub(r"`([^`]+)`", lambda m: st(m.group(1), "1"), i.finding.title)
            lines.append(f"{indent}  {st('-', '35')} {title}  {st(i.finding.rule, '2')}  "
                         + st(_ignored_note(i, config), "2"))
    return lines + [""]


def _views_count(s: dict) -> str:
    """" · 3 views · 1 materialized view", or nothing when the schema has no views."""
    if "views" not in s:
        return ""
    parts = [f"{s['views']} {'view' if s['views'] == 1 else 'views'}"]
    if s["materialized_views"]:
        parts.append(f"{s['materialized_views']} materialized "
                     f"{'view' if s['materialized_views'] == 1 else 'views'}")
    return " · " + " · ".join(parts)


class _Style:
    def __init__(self, color: bool):
        self.color = color

    def __call__(self, text: str, code: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.color else text


_SEV_COLOR = {"high": "31;1", "medium": "33;1", "low": "33", "info": "36"}


def to_text(report: Report, color: bool = False, verbose: bool = False) -> str:
    st = _Style(color)
    s = report.summary()
    def tick(t):
        return re.sub(r"`([^`]+)`", lambda m: st(m.group(1), "1"), t)
    lines = [
        st(f"dbsight · {report.schema.database or 'schema'} ({report.schema.dialect})", "1"),
        "",
        f"  {s['tables']} tables · {s['columns']} columns · {s['relations']} relations"
        f" · {s['inferred_relations']} inferred · {s['clusters']} clusters" + _views_count(s),
        "  " + st(f"{s['orphans']} orphan tables", "31" if s["orphans"] else "32")
        + (": " + ", ".join(report.orphans[:12]) + (" …" if len(report.orphans) > 12 else "") if s["orphans"] else ""),
        "",
    ]
    if not report.findings:
        lines += [st("  No issues found. ✨", "32"), ""]
        lines += _text_ignored(report.ignored, report.config, st, verbose)
        return "\n".join(lines).rstrip("\n") + "\n"

    counts = "  ".join(st(f"{s['findings'][sev]} {sev}", _SEV_COLOR[sev]) for sev in SEVERITIES)
    lines += [f"  Findings: {counts}", ""]
    for f in report.findings:
        tag = st(f"{f.severity.upper():<6}", _SEV_COLOR[f.severity])
        lines.append(f"  {tag} {tick(f.title)}  {st(f.rule, '2')}")
        if verbose:
            lines.append(f"         {st(tick(f.detail), '2')}")
            if f.suggestion:
                for sql_line in f.suggestion.splitlines():
                    lines.append(f"         {st(sql_line, '32')}")
            lines.append("")
    if not verbose:
        lines.append("")
    lines += _text_ignored(report.ignored, report.config, st, verbose)
    return "\n".join(lines).rstrip("\n") + "\n"


# --------------------------------------------------------------------------- #
# Diffs
# --------------------------------------------------------------------------- #

_MARK = {"added": "+", "removed": "-", "changed": "~"}
_MARK_COLOR = {"added": "32", "removed": "31", "changed": "33"}
_MD_MARK = {"added": "➕", "removed": "➖", "changed": "✏️"}


def _by_table(changes: list[Change]) -> dict[str, list[Change]]:
    grouped: dict[str, list[Change]] = defaultdict(list)
    for c in changes:
        if c.object not in VIEW_OBJECTS:
            grouped[c.table].append(c)
    return grouped


def _view_changes(changes: list[Change]) -> list[Change]:
    return [c for c in changes if c.object in VIEW_OBJECTS]


def _change_line(c: Change) -> str:
    """``column `email` TEXT NOT NULL``, ``index `ix_a` (a)`` ..."""
    name = f" `{c.name}`" if c.name and c.object in ("column", "foreign key", "index") else ""
    return f"{c.object}{name}" + (f": {c.detail}" if c.kind == "changed" else f" {c.detail}")


def _diff_counts(d: SchemaDiff) -> str:
    s = d.summary()
    tables = s["tables_added"] + s["tables_removed"] + s["tables_changed"]
    parts = []
    views = s["views_added"] + s["views_removed"] + s["views_changed"]
    if tables or not views:
        parts.append(f"{tables} {'table' if tables == 1 else 'tables'}: {s['tables_added']} added · "
                     f"{s['tables_removed']} removed · {s['tables_changed']} changed")
    if views:
        parts.append(f"{views} {'view' if views == 1 else 'views'}: {s['views_added']} added · "
                     f"{s['views_removed']} removed · {s['views_changed']} changed")
    return "; ".join(parts) + f" ({s['changes']} {'change' if s['changes'] == 1 else 'changes'})"


def to_diff_text(d: SchemaDiff, color: bool = False, verbose: bool = False) -> str:
    st = _Style(color)
    def tick(t):
        return re.sub(r"`([^`]+)`", lambda m: st(m.group(1), "1"), t)
    lines = [st(f"dbsight diff · {d.old_label} → {d.new_label}", "1"), ""]
    lines += [f"  note: {n}" for n in d.notes]
    if not d.changes:
        lines.append(st("  No schema changes.", "32"))
    else:
        lines += [f"  {_diff_counts(d)}", ""]
        for tid, cs in _by_table(d.changes).items():
            table_change = next((c for c in cs if c.object == "table"), None)
            if table_change:
                k = table_change.kind
                lines.append(f"  {st(_MARK[k], _MARK_COLOR[k])} table {st(tid, '1')} ({table_change.detail})")
                continue
            lines.append(f"  {st('~', _MARK_COLOR['changed'])} table {st(tid, '1')}")
            for c in cs:
                lines.append(f"      {st(_MARK[c.kind], _MARK_COLOR[c.kind])} {tick(_change_line(c))}")
        for c in _view_changes(d.changes):
            lines.append(f"  {st(_MARK[c.kind], _MARK_COLOR[c.kind])} {c.object} {st(c.table, '1')} ({c.detail})")
            if verbose and c.kind == "changed":
                for line in definition_diff(c.before, c.after):
                    code = "32" if line.startswith("+") else "31" if line.startswith("-") else "2"
                    lines.append(f"      {st(line, code)}")
    lines.append("")

    def findings(title: str, fs: list[Finding], show_fix: bool) -> None:
        if not fs:
            return
        lines.append(f"  {title} ({len(fs)}):")
        for f in fs:
            tag = st(f"{f.severity.upper():<6}", _SEV_COLOR[f.severity])
            lines.append(f"    {tag} {tick(f.title)}  {st(f.rule, '2')}")
            if verbose and show_fix:
                lines.append(f"           {st(tick(f.detail), '2')}")
                for sql_line in (f.suggestion or "").splitlines():
                    lines.append(f"           {st(sql_line, '32')}")
                lines.append("")
        if not (verbose and show_fix):
            lines.append("")

    if not d.new_findings and not d.resolved_findings:
        lines += ["  No new or resolved findings.", ""]
    findings(st("New findings", "31;1" if d.new_findings else "1"), d.new_findings, True)
    findings(st("Resolved findings", "32;1"), d.resolved_findings, False)
    lines += _text_ignored(d.ignored_findings, d.config, st, verbose, what="new findings")
    return "\n".join(lines).rstrip("\n") + "\n"


def to_diff_markdown(d: SchemaDiff) -> str:
    s = d.summary()
    sev = s["new_findings_by_severity"]
    out = [
        "## dbsight: schema diff",
        "",
        f"`{d.old_label}` → `{d.new_label}`",
        "",
        "| Tables added | Tables removed | Tables changed | New findings | Resolved findings |",
        "|---:|---:|---:|---:|---:|",
        f"| {s['tables_added']} | {s['tables_removed']} | {s['tables_changed']} "
        f"| {s['new_findings']} | {s['resolved_findings']} |",
        "",
    ]
    if s["views_added"] + s["views_removed"] + s["views_changed"]:
        out += [f"Views: {s['views_added']} added · {s['views_removed']} removed · "
                f"{s['views_changed']} changed.", ""]
    out += [f"> note: {n}" for n in d.notes] + ([""] if d.notes else [])

    out += ["### Schema changes", ""]
    if not d.changes:
        out += ["No schema changes.", ""]
    for tid, cs in _by_table(d.changes).items():
        table_change = next((c for c in cs if c.object == "table"), None)
        if table_change:
            out.append(f"- {_MD_MARK[table_change.kind]} table `{tid}` {table_change.kind} "
                       f"({table_change.detail})")
            continue
        out.append(f"- {_MD_MARK['changed']} table `{tid}`")
        out += [f"  - {_MD_MARK[c.kind]} {_change_line(c)}" for c in cs]
    for c in _view_changes(d.changes):
        out.append(f"- {_MD_MARK[c.kind]} {c.object} `{c.table}` {c.kind} ({c.detail})")
        if c.kind == "changed" and _ws(c.before) != _ws(c.after):
            out += ["", "  ```diff", *(f"  {line}" for line in definition_diff(c.before, c.after)), "  ```"]
    if d.changes:
        out.append("")

    counts = " · ".join(f"{_ICON[k]} {sev[k]} {k}" for k in SEVERITIES if sev[k])
    out += [f"### New findings ({len(d.new_findings)})" + (f": {counts}" if counts else ""), ""]
    if not d.new_findings:
        out += ["None. ✨", ""]
    for f in d.new_findings:
        out += [f"<details><summary>{_ICON[f.severity]} {_md_inline(f.title)} · <code>{f.rule}</code>"
                "</summary>", "", f.detail, ""]
        if f.suggestion:
            out += ["```sql", f.suggestion, "```", ""]
        out += ["</details>", ""]
    if d.resolved_findings:
        out += [f"### Resolved findings ({len(d.resolved_findings)})", ""]
        out += [f"- ✅ {f.title} · `{f.rule}`" for f in d.resolved_findings]
        out.append("")
    out += _md_ignored(d.ignored_findings, d.config, "Ignored new findings")
    return "\n".join(out).rstrip("\n") + "\n"


def _md_inline(title: str) -> str:
    """Backticks don't render inside <summary>: use <code> there."""
    escaped = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)


def to_diff_json(d: SchemaDiff) -> str:
    return json.dumps(d.to_dict(), indent=2, ensure_ascii=False) + "\n"
