"""Output formats: interactive HTML, Markdown, Mermaid, Graphviz DOT, JSON and
a plain-text terminal report."""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from datetime import datetime, timezone
from importlib import resources

from . import REPO_URL, __version__
from .analysis import SEVERITIES, Report

VENDOR_FILES = ["cytoscape.min.js", "layout-base.js", "cose-base.js", "cytoscape-fcose.js"]


def _static(name: str) -> str:
    return resources.files("dbsight").joinpath("static", name).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# HTML
# --------------------------------------------------------------------------- #


def html_payload(report: Report) -> dict:
    tables = []
    for t in report.schema.tables:
        d = asdict(t)
        d["id"] = t.id
        d["degree"] = report.degree.get(t.id, 0)
        tables.append(d)
    return {
        "meta": {
            "database": report.schema.database,
            "dialect": report.schema.dialect,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "version": __version__,
            "repo": REPO_URL,
            "notes": report.schema.notes,
        },
        "summary": report.summary(),
        "tables": tables,
        "edges": [asdict(e) for e in report.edges],
        "findings": [asdict(f) for f in report.findings],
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
    """Mermaid ``erDiagram``; renders natively in GitHub Markdown."""
    lines = ["erDiagram"]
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
    for e in report.edges:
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
        out.append("No issues found. ✨")
    return "\n".join(out) + "\n"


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
        f" · {s['inferred_relations']} inferred · {s['clusters']} clusters",
        "  " + st(f"{s['orphans']} orphan tables", "31" if s["orphans"] else "32")
        + (": " + ", ".join(report.orphans[:12]) + (" …" if len(report.orphans) > 12 else "") if s["orphans"] else ""),
        "",
    ]
    if not report.findings:
        lines.append(st("  No issues found. ✨", "32"))
        return "\n".join(lines) + "\n"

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
    return "\n".join(lines) + "\n"
